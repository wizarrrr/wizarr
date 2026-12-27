"""Tests for RobustFileSystemCache — corrupt/empty file handling (GitHub #1180)."""

import os
import stat
import struct
import time
from pathlib import Path

import pytest

from app.utils import session_cache
from app.utils.session_cache import RobustFileSystemCache


@pytest.fixture
def cache_dir(tmp_path):
    d = tmp_path / "sessions"
    d.mkdir()
    return d


class TestStartupCleanup:
    """_cleanup_stale_files removes corrupt files at init."""

    def test_removes_empty_files(self, cache_dir):
        # Create a 0-byte file (the exact scenario from #1180)
        (cache_dir / "empty_session").write_bytes(b"")

        cache = RobustFileSystemCache(str(cache_dir))
        assert not (cache_dir / "empty_session").exists()
        # Cache should still work after cleanup
        cache.set("key", "value")
        assert cache.get("key") == "value"

    def test_removes_truncated_files(self, cache_dir):
        # File with fewer than 4 bytes (truncated header)
        (cache_dir / "truncated").write_bytes(b"\x00\x01")

        RobustFileSystemCache(str(cache_dir))
        assert not (cache_dir / "truncated").exists()

    def test_keeps_valid_files(self, cache_dir):
        # Create a valid cache file (4-byte header + pickled data)
        expires = int(time.time()) + 3600  # 1 hour from now
        header = struct.pack("I", expires)
        (cache_dir / "valid_session").write_bytes(header + b"some_data")

        RobustFileSystemCache(str(cache_dir))
        assert (cache_dir / "valid_session").exists()


class TestRemoveExpired:
    """_remove_expired deletes corrupt files instead of logging forever."""

    def test_removes_empty_file_during_expiry_check(self, cache_dir):
        cache = RobustFileSystemCache(str(cache_dir))

        # Sneak in a 0-byte file after init
        (cache_dir / "empty_after_init").write_bytes(b"")

        # Trigger expiry check
        cache._remove_expired(time.time())

        assert not (cache_dir / "empty_after_init").exists()

    def test_removes_truncated_file_during_expiry_check(self, cache_dir):
        cache = RobustFileSystemCache(str(cache_dir))

        (cache_dir / "short_header").write_bytes(b"\x00")

        cache._remove_expired(time.time())

        assert not (cache_dir / "short_header").exists()

    def test_removes_only_expired_files(self, cache_dir):
        cache = RobustFileSystemCache(str(cache_dir))
        cache.set("expired", "data", timeout=1)
        cache.set("fresh", "data", timeout=3600)
        cache.set("no_expiry", "data", timeout=0)

        # A "now" in the future makes the first entry expired without a sleep.
        cache._remove_expired(time.time() + 60)

        assert not Path(cache._get_filename("expired")).exists()
        assert Path(cache._get_filename("fresh")).exists()
        assert Path(cache._get_filename("no_expiry")).exists()


SIGNED_IN = {"_permanent": True, "_user_id": "1:token"}
ANONYMOUS = {"_permanent": True, "csrf_token": "token"}


def _exists(cache, key):
    return Path(cache._get_filename(key)).exists()


class TestPruneOrder:
    """Over the threshold: expired files, then anonymous sessions, then the rest."""

    def test_anonymous_sessions_go_before_a_signed_in_session(self, cache_dir):
        cache = RobustFileSystemCache(str(cache_dir), threshold=10)
        cache.set("admin", SIGNED_IN, timeout=3600)  # the oldest session

        for number in range(30):
            cache.set(f"visitor-{number}", ANONYMOUS, timeout=3600 + number)

        assert cache.get("admin") == SIGNED_IN
        # cachelib prunes before it writes: one file more than the threshold
        assert cache._file_count <= 11
        assert len(list(cache._list_dir())) == cache._file_count

    def test_expired_files_go_first(self, cache_dir):
        cache = RobustFileSystemCache(str(cache_dir), threshold=5)
        for number in range(3):
            cache.set(f"old-{number}", SIGNED_IN, timeout=3600)
            with Path(cache._get_filename(f"old-{number}")).open("r+b") as f:
                f.write(struct.pack("I", int(time.time()) - 10))
        for number in range(3):
            cache.set(f"visitor-{number}", ANONYMOUS, timeout=3600)

        cache.set("visitor-3", ANONYMOUS, timeout=3600)  # over the threshold

        assert not any(_exists(cache, f"old-{number}") for number in range(3))
        assert all(_exists(cache, f"visitor-{number}") for number in range(4))

    def test_with_only_signed_in_sessions_the_oldest_goes(self, cache_dir):
        cache = RobustFileSystemCache(str(cache_dir), threshold=4)
        for number in range(6):
            cache.set(f"admin-{number}", SIGNED_IN, timeout=100 + number)

        # Signed-in sessions go only as far as the threshold.
        assert not _exists(cache, "admin-0")
        assert all(_exists(cache, f"admin-{number}") for number in range(1, 6))

    def test_corrupt_file_goes_during_a_prune(self, cache_dir):
        cache = RobustFileSystemCache(str(cache_dir), threshold=3)
        cache.set("admin", SIGNED_IN, timeout=3600)
        cache.set("broken", ANONYMOUS, timeout=3600)
        with Path(cache._get_filename("broken")).open("r+b") as f:
            f.seek(4)
            f.write(b"not a pickle")
        for number in range(3):
            cache.set(f"visitor-{number}", ANONYMOUS, timeout=3600)

        assert not _exists(cache, "broken")
        assert cache.get("admin") == SIGNED_IN


def test_signed_in_admin_survives_many_new_visitors(app, admin_user, tmp_path):
    from app import create_app
    from tests.conftest import TestConfig

    class SmallSessionStore(TestConfig):
        SESSION_CACHELIB = RobustFileSystemCache(
            str(tmp_path / "sessions"), threshold=20, mode=0o600
        )

    small = create_app(SmallSessionStore)  # type: ignore[arg-type]
    store = SmallSessionStore.SESSION_CACHELIB
    admin = small.test_client()
    with admin.session_transaction() as sess:
        sess["_user_id"] = admin_user.get_id()
        sess["_fresh"] = True
    assert admin.get("/admin").status_code == 200

    for _visitor in range(60):
        # Each new visitor of the login page gets a session (CSRF token).
        assert small.test_client().get("/login").status_code == 200

    assert store._file_count <= 21  # one more than the threshold, see above
    assert admin.get("/admin").status_code == 200


IN_PROGRESS = {"_permanent": True, "invite_plex_user": {"code": "X", "user_id": 1}}


class TestPruneGroups:
    """Anonymous sessions, then steps in progress, then signed-in sessions."""

    def test_anonymous_sessions_go_before_steps_in_progress(self, cache_dir):
        cache = RobustFileSystemCache(str(cache_dir), threshold=10)
        for number in range(3):
            cache.set(f"step-{number}", IN_PROGRESS, timeout=3600)

        for number in range(30):
            cache.set(f"visitor-{number}", ANONYMOUS, timeout=3600 + number)

        assert all(_exists(cache, f"step-{number}") for number in range(3))

    def test_steps_in_progress_go_before_a_signed_in_session(self, cache_dir):
        cache = RobustFileSystemCache(str(cache_dir), threshold=10)
        cache.set("admin", SIGNED_IN, timeout=3600)  # the oldest session

        for number in range(30):
            cache.set(f"step-{number}", IN_PROGRESS, timeout=3600 + number)

        assert cache.get("admin") == SIGNED_IN
        assert not _exists(cache, "step-0")

    def test_directories_are_skipped_without_a_traceback(self, cache_dir, caplog):
        (cache_dir / "subdir").mkdir()
        cache = RobustFileSystemCache(str(cache_dir), threshold=3)

        for number in range(10):
            cache.set(f"visitor-{number}", ANONYMOUS, timeout=3600)

        assert (cache_dir / "subdir").is_dir()
        assert not [record for record in caplog.records if record.exc_info]


def test_negative_threshold_becomes_100(cache_dir, caplog):
    cache = RobustFileSystemCache(str(cache_dir), threshold=-1)

    assert cache._threshold == 100
    assert "negative" in caplog.text


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, 10000), ("0", 0), ("50", 100), ("-5", 100), ("20000", 20000)],
)
def test_session_file_threshold_setting(monkeypatch, caplog, value, expected):
    from app.config import session_file_threshold

    if value is None:
        monkeypatch.delenv("SESSION_FILE_THRESHOLD", raising=False)
    else:
        monkeypatch.setenv("SESSION_FILE_THRESHOLD", value)

    assert session_file_threshold() == expected
    assert ("below 100" in caplog.text) is (value in ("50", "-5"))


def test_invitee_in_progress_survives_many_new_visitors(app, session, tmp_path):
    from app import create_app
    from app.models import Invitation, MediaServer
    from tests.conftest import TestConfig

    class SmallSessionStore(TestConfig):
        SESSION_CACHELIB = RobustFileSystemCache(
            str(tmp_path / "sessions"), threshold=20, mode=0o600
        )

    server = MediaServer(name="J", server_type="jellyfin", url="http://j.lan")
    invitation = Invitation(code="FLOOD001", used=False, unlimited=True)
    invitation.servers.append(server)
    session.add_all([server, invitation])
    session.commit()
    small = create_app(SmallSessionStore)  # type: ignore[arg-type]
    invitee = small.test_client()
    assert invitee.get("/j/FLOOD001").status_code == 200
    # The invitee's session expires first: as an anonymous session, it would
    # go first.
    store = SmallSessionStore.SESSION_CACHELIB
    for fname in store._list_dir():
        with Path(fname).open("r+b") as f:
            f.write(struct.pack("I", int(time.time()) + 600))

    for _visitor in range(60):
        small.test_client().get("/login")

    with invitee.session_transaction() as sess:
        assert "wizarr_invite_code" in sess


@pytest.fixture
def refused_chmod(monkeypatch):
    """A data folder that refuses chmod, and the waits that cachelib makes."""

    def chmod(*_args, **_kwargs):
        raise PermissionError(1, "Operation not permitted")

    waits: list[float] = []
    monkeypatch.setattr("cachelib.file.sleep", waits.append)
    monkeypatch.setattr(os, "chmod", chmod)
    monkeypatch.setattr(session_cache, "_chmod_warning_logged", False)
    return waits


class TestRefusedChmod:
    """GitHub #1476: a TrueNAS dataset with restricted ACLs refuses chmod.

    cachelib tries again for about 16 seconds at each write.
    """

    def test_a_write_does_not_wait(self, cache_dir, refused_chmod, caplog):
        cache = RobustFileSystemCache(str(cache_dir), mode=0o600)

        assert cache.set("one", SIGNED_IN) is True
        assert cache.set("two", ANONYMOUS) is True

        assert cache.get("one") == SIGNED_IN
        assert cache.get("two") == ANONYMOUS
        assert refused_chmod == []
        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1  # not one for each write
        assert str(cache_dir) in warnings[0].getMessage()

    def test_the_file_is_private_without_the_chmod(self, cache_dir, refused_chmod):
        cache = RobustFileSystemCache(str(cache_dir), mode=0o600)
        old_umask = os.umask(0)
        try:
            cache.set("key", SIGNED_IN)
        finally:
            os.umask(old_umask)

        mode = Path(cache._get_filename("key")).stat().st_mode
        assert stat.S_IMODE(mode) == 0o600

    def test_other_operations_still_try_again(self, cache_dir, refused_chmod):
        cache = RobustFileSystemCache(str(cache_dir))
        answers = [PermissionError(13, "Permission denied"), "done"]

        def busy():
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        assert cache._run_safely(busy) == "done"
        assert len(refused_chmod) == 1

    def test_sign_in_does_not_wait(self, app, admin_user, tmp_path, refused_chmod):
        from app import create_app
        from tests.conftest import TestConfig

        class RefusedChmod(TestConfig):
            SESSION_CACHELIB = RobustFileSystemCache(
                str(tmp_path / "sessions"), threshold=20, mode=0o600
            )

        client = create_app(RefusedChmod).test_client()  # type: ignore[arg-type]
        assert client.get("/login").status_code == 200
        response = client.post(
            "/login", data={"username": "testadmin", "password": "TestPass123"}
        )

        assert response.status_code == 302
        assert client.get("/admin").status_code == 200
        assert refused_chmod == []
