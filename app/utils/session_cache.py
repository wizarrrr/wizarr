"""
Robust session cache wrapper that handles corrupt and stale session files gracefully.

Addresses:
- 0-byte cache files left by interrupted container restarts (GitHub #1180)
- Stale file handle errors (errno 116) from network storage / container restarts
- Data folders that refuse chmod, for example a TrueNAS dataset with restricted
  ACLs (GitHub #1476)
- The order of removal when there are more files than the threshold:
  expired files, then sessions without a sign-in or a step in progress, then
  sessions with an invitation or sign-in step in progress, and signed-in
  sessions last
"""

import contextlib
import logging
import os
import struct
import time
from pathlib import Path

from cachelib.file import FileSystemCache

# A session with one of these keys has an invitation or sign-in step in
# progress: an invite page, the Plex step, the wizard after a signup, or a
# password that waits for its passkey.
IN_PROGRESS_KEYS = frozenset(
    {
        "wizarr_invite_code",
        "invitation_in_progress",
        "invite_plex_user",
        "wizard_access",
        "pending_2fa_user_id",
    }
)
SIGNED_IN_KEY = "_user_id"

# A prune removes files until this part of the threshold is left, so that
# the next prune comes only after many new sessions. Signed-in sessions go
# only as far as the threshold itself.
PRUNE_TO = 0.9

# A smaller positive threshold is kept as it is; a negative one becomes this.
DEFAULT_THRESHOLD = 100

# True after the first warning about a folder that refuses chmod.
_chmod_warning_logged = False


class RobustFileSystemCache(FileSystemCache):
    """
    A FileSystemCache wrapper that automatically removes corrupt or stale
    session files instead of logging warnings indefinitely.
    """

    def __init__(self, cache_dir, **kwargs):
        self.cache_dir = cache_dir
        threshold = kwargs.get("threshold")
        if threshold is not None and threshold < 0:
            logging.warning(
                "Session file threshold %s is negative; using %s",
                threshold,
                DEFAULT_THRESHOLD,
            )
            kwargs["threshold"] = DEFAULT_THRESHOLD
        super().__init__(cache_dir, **kwargs)
        self._cleanup_stale_files()

    def _run_safely(self, fn, *args, **kwargs):
        """Do not try a refused chmod again.

        cachelib tries again for about 16 seconds after each PermissionError.
        That helps with a file that another process has open. A folder that
        refuses chmod always refuses it, and each session write then waited
        (GitHub #1476). The chmod is not necessary for the default mode:
        cachelib makes the file with tempfile.mkstemp, which gives it 0600.
        """
        if fn is not os.chmod:
            return super()._run_safely(fn, *args, **kwargs)
        try:
            return fn(*args, **kwargs)
        except PermissionError as error:
            global _chmod_warning_logged
            if not _chmod_warning_logged:
                _chmod_warning_logged = True
                logging.warning(
                    "The folder %s does not let Wizarr set file permissions (%s). "
                    "Sessions still work. Wizarr logs this one time only.",
                    self.cache_dir,
                    error.strerror,
                )
            return None

    def _handle_stale_file_error(
        self, operation_name: str, filename: str, error: OSError
    ):
        """Handle stale file handle errors by logging and attempting recovery."""
        if error.errno == 116:  # Stale file handle
            logging.warning(
                f"Stale file handle in session cache during {operation_name}: {filename}. "
                f"This typically happens after container restarts or network storage issues. "
                f"Attempting to continue..."
            )
            try:
                # Try to remove the problematic file
                if Path(filename).exists():
                    Path(filename).unlink()
                    logging.info(f"Removed stale session file: {filename}")
            except OSError as cleanup_error:
                logging.warning(
                    f"Could not cleanup stale file {filename}: {cleanup_error}"
                )
        else:
            # Re-raise non-stale file handle errors
            raise error

    def set(self, key, value, timeout=None, mgmt_element=False):
        """Set a cache value with stale file handle error recovery."""
        try:
            return super().set(key, value, timeout, mgmt_element=mgmt_element)
        except OSError as e:
            filename = self._get_filename(key)
            self._handle_stale_file_error("set", filename, e)
            # Retry once after cleanup
            try:
                return super().set(key, value, timeout, mgmt_element=mgmt_element)
            except OSError as retry_error:
                if retry_error.errno == 116:
                    logging.error(
                        f"Session cache set failed twice for {key}. "
                        f"Consider switching to a different session backend."
                    )
                    return False
                raise retry_error

    def get(self, key):
        """Get a cache value with stale file handle error recovery."""
        try:
            return super().get(key)
        except OSError as e:
            filename = self._get_filename(key)
            self._handle_stale_file_error("get", filename, e)
            # Return None for stale file handle errors (session will be recreated)
            return None

    def delete(self, key, mgmt_element=False):
        """Delete a cache value with stale file handle error recovery."""
        try:
            return super().delete(key, mgmt_element=mgmt_element)
        except OSError as e:
            filename = self._get_filename(key)
            self._handle_stale_file_error("delete", filename, e)
            # Consider delete successful for stale files (they're gone anyway)
            return True

    def _remove_expired(self, now: float) -> None:
        """Remove expired cache files, deleting corrupt/empty files instead of
        logging warnings forever (fixes GitHub #1180)."""
        for fname in self._list_dir():
            try:
                with self._safe_stream_open(fname, "rb") as f:
                    header = f.read(4)
                if len(header) < 4:
                    # Corrupt or empty file — remove it silently
                    Path(fname).unlink()
                    self._update_count(delta=-1)
                    continue
                expires = struct.unpack("I", header)[0]
                if expires != 0 and expires < now:
                    Path(fname).unlink()
                    self._update_count(delta=-1)
            except FileNotFoundError:
                pass
            except OSError as e:
                if e.errno == 116:  # Stale file handle
                    self._try_remove(fname)
                else:
                    logging.warning(
                        "Exception raised while handling cache file '%s'",
                        fname,
                        exc_info=True,
                    )
            except (EOFError, struct.error):
                # Corrupt file — remove it
                self._try_remove(fname)

    def _list_dir(self):
        """The session files: other entries, such as directories, are skipped."""
        return (fname for fname in super()._list_dir() if Path(fname).is_file())

    def _prune(self) -> None:
        """Make room when there are more files than the threshold.

        The files go in this order, the file that expires first first in each
        group: expired files; sessions without a sign-in or a step in
        progress; sessions with a step in progress (IN_PROGRESS_KEYS); and
        signed-in sessions last, only as far as the threshold.
        """
        if not self._over_threshold():
            return
        self._remove_expired(time.time())
        if not self._over_threshold():
            return

        count = self._file_count
        prune_to = int(self._threshold * PRUNE_TO)
        anonymous, protected, removed = self._sessions_by_kind()
        # (number of files to keep, filename), in the order of removal
        order = [(prune_to, fname) for _expires, fname in sorted(anonymous)]
        order += [
            (self._threshold if group == 1 else prune_to, fname)
            for group, _expires, fname in sorted(protected)
        ]
        for keep, fname in order:
            if count - removed <= keep:
                break
            self._try_remove(fname)
            removed += 1
        if removed:  # _update_count(delta=0) would set the count to 0
            self._update_count(delta=-removed)

    def _sessions_by_kind(self) -> tuple[list, list, int]:
        """Sort the files into anonymous and protected sessions.

        Returns (anonymous, protected, removed). anonymous holds
        (expiry, filename) pairs. protected holds (group, expiry, filename):
        group 0 for a step in progress, 1 for a signed-in session. removed is
        the number of corrupt files that this method removed.
        """
        anonymous: list[tuple[int, str]] = []
        protected: list[tuple[int, int, str]] = []
        removed = 0
        for fname in self._list_dir():
            try:
                with self._safe_stream_open(fname, "rb") as f:
                    expires = struct.unpack("I", f.read(4))[0]
                    data = self.serializer.load(f)
            except FileNotFoundError:
                continue
            except OSError as e:
                if e.errno == 116:  # Stale file handle
                    self._try_remove(fname)
                    removed += 1
                continue
            except Exception:
                # Corrupt file
                self._try_remove(fname)
                removed += 1
                continue
            keys = data.keys() if isinstance(data, dict) else set()
            if SIGNED_IN_KEY in keys:
                protected.append((1, expires, fname))
            elif IN_PROGRESS_KEYS & keys:
                protected.append((0, expires, fname))
            else:
                anonymous.append((expires, fname))
        return anonymous, protected, removed

    @staticmethod
    def _try_remove(fname: str) -> None:
        """Best-effort removal of a cache file."""
        with contextlib.suppress(OSError):
            Path(fname).unlink()

    def _cleanup_stale_files(self) -> None:
        """Clean up stale or corrupt session files at startup."""
        try:
            session_dir = Path(self.cache_dir)
            if not session_dir.exists():
                return

            bad_files: list[Path] = []
            for cache_file in session_dir.glob("*"):
                if not cache_file.is_file():
                    continue
                try:
                    # Empty files are corrupt — the header is a 4-byte struct
                    if cache_file.stat().st_size < 4:
                        bad_files.append(cache_file)
                        continue
                    with cache_file.open("rb") as f:
                        f.read(4)
                except OSError as e:
                    if e.errno == 116:  # Stale file handle
                        bad_files.append(cache_file)

            if bad_files:
                logging.info(
                    "Found %d corrupt/stale session files at startup, cleaning up...",
                    len(bad_files),
                )
                for bad_file in bad_files:
                    try:
                        bad_file.unlink()
                    except OSError as cleanup_error:
                        logging.warning(
                            "Could not cleanup session file %s: %s",
                            bad_file,
                            cleanup_error,
                        )

        except Exception as e:
            logging.warning("Session cache startup cleanup failed: %s", e)
