"""What the invite page shows about an invitation: servers, libraries, expiry.

The values are read when the template uses them, so the workflows can give
the summary without database access of their own.
"""

from dataclasses import dataclass

from app.models import Invitation, MediaServer


@dataclass(frozen=True)
class InviteSummary:
    invitation: Invitation
    servers: list[MediaServer]

    @property
    def expires(self):
        """When the invitation link expires, or None for never."""
        return self.invitation.expires

    @property
    def duration_days(self) -> int | None:
        """For how many days the account stays active, or None for no limit."""
        duration = (self.invitation.duration or "").strip()
        return int(duration) if duration.isdigit() and int(duration) > 0 else None

    def libraries(self, server: MediaServer) -> list[str]:
        """The library names that the invitation gives on *server*.

        The same rule as the media clients: the libraries chosen on the
        invitation, else all enabled libraries of the server.
        """
        chosen = list(self.invitation.libraries or [])
        if chosen:
            return [lib.name for lib in chosen if lib.server_id == server.id]
        return [lib.name for lib in server.libraries if lib.enabled]

    @property
    def library_names(self) -> list[str]:
        """The library names of all servers, without duplicates, in order."""
        names: list[str] = []
        for server in self.servers:
            names.extend(n for n in self.libraries(server) if n not in names)
        return names
