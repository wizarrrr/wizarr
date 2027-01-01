"""A small mail server on this computer, for the tests of the emails.

It speaks SMTP on a free port of 127.0.0.1 and keeps each message. No test
sends an email to a real server.
"""

import base64
import contextlib
import datetime
import ipaddress
import socketserver
import ssl
import threading
from email import message_from_bytes, policy
from email.message import EmailMessage
from pathlib import Path

HOST = "127.0.0.1"


class FakeSMTP(socketserver.ThreadingTCPServer):
    """``refuse`` gives an answer other than the normal one to a command.

    For example ``{"RCPT": "550 5.1.1 No such user"}``. ``silent`` accepts
    connections and never answers. ``accounts`` are the names and passwords
    for AUTH; without them, the server has no AUTH. ``tls`` is a context for
    STARTTLS, or for each connection with ``implicit_tls``.

    ``close_at`` closes the connection at a command: ``{"MAIL": 10}`` closes at
    the MAIL command after 10 messages of a connection. ``"TEXT"`` is the end
    of the text of a message, before the answer. ``drip`` says something each
    0.1 s and never ends its answer, from this point on: "CONNECT", "TLS"
    or a command. ``flood`` does the same without a pause. ``before_tls`` is
    text in the same packet as the answer to STARTTLS, before the handshake.
    """

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self):
        self.refuse: dict[str, str] = {}
        self.silent = False
        self.close_at: dict[str, int] = {}
        self.drip = ""
        self.flood = False
        self.before_tls = ""
        self.accounts: dict[str, str] = {}
        self.tls: ssl.SSLContext | None = None
        self.implicit_tls = False
        self.connections = 0
        self.commands: list[str] = []
        self.signed_in: list[str] = []
        self.recipients: list[str] = []
        self.messages: list[EmailMessage] = []
        # Called when a message arrives, before the server accepts it.
        self.on_message = lambda _message: None
        # Called when a command arrives, before the server answers it.
        self.on_command = lambda _verb: None
        self._stop = threading.Event()
        super().__init__((HOST, 0), _Conversation)
        self._thread = threading.Thread(
            target=self.serve_forever, args=(0.02,), daemon=True
        )
        self._thread.start()

    @property
    def port(self) -> int:
        return self.server_address[1]

    def handle_error(self, request, client_address):
        """A client that goes away is normal here: print nothing."""

    def close(self):
        self._stop.set()
        self.shutdown()
        self.server_close()


class _Conversation(socketserver.StreamRequestHandler):
    server: FakeSMTP

    def _say(self, answer: str) -> None:
        self.wfile.write(f"{answer}\r\n".encode())

    def _never_ends(self, text: bytes = b"220-wait\r\n") -> None:
        with contextlib.suppress(OSError):
            while not self.server._stop.wait(0 if self.server.flood else 0.1):
                self.request.sendall(text)

    def _closes(self, point: str, taken: int) -> bool:
        return taken >= self.server.close_at.get(point, 1_000_000)

    def _start_tls(self) -> None:
        assert self.server.tls is not None
        if self.server.drip == "TLS":
            # The start of a TLS record with 16,000 bytes, and then its bytes.
            self.request.sendall(b"\x16\x03\x03\x3e\x80\x02\x00\x3e\x7c")
            self._never_ends(b"\x00")
            raise ConnectionError
        self.request = self.server.tls.wrap_socket(self.request, server_side=True)
        self.rfile = self.request.makefile("rb")
        self.wfile = self.request.makefile("wb", buffering=0)

    def handle(self) -> None:
        server = self.server
        server.connections += 1
        if server.silent:
            server._stop.wait(60)
            return
        if server.drip == "CONNECT":
            self._never_ends()
            return
        secure = server.implicit_tls
        taken = 0
        if secure:
            self._start_tls()
        self._say(server.refuse.get("CONNECT", "220 mail.example.com ready"))
        while line := self.rfile.readline():
            text = line.decode().strip()
            verb = text.split(" ", 1)[0].upper()
            server.commands.append(verb)
            server.on_command(verb)
            if verb == server.drip:
                self._never_ends()
                return
            if self._closes(verb, taken):
                return
            if verb in server.refuse:
                self._say(server.refuse[verb])
            elif verb == "EHLO":
                names = ["mail.example.com"]
                if server.tls and not secure:
                    names.append("STARTTLS")
                if server.accounts:
                    names.append("AUTH PLAIN")
                for name in names[:-1]:
                    self._say(f"250-{name}")
                self._say(f"250 {names[-1]}")
            elif verb == "STARTTLS":
                self._say(f"220 go\r\n{server.before_tls}".strip())
                self._start_tls()
                secure = True
            elif verb == "AUTH":
                self._auth(text)
            elif verb == "RCPT":
                server.recipients.append(text.partition("<")[2].partition(">")[0])
                self._say("250 ok")
            elif verb == "DATA":
                self._say("354 go")
                self._read_message()
                if self._closes("TEXT", taken):
                    return
                self._say("250 2.0.0 accepted")
                taken += 1
            elif verb == "QUIT":
                self._say("221 bye")
                return
            else:
                self._say("250 ok")

    def _auth(self, text: str) -> None:
        _, name, password = base64.b64decode(text.split()[2]).decode().split("\0")
        if self.server.accounts.get(name) == password:
            self.server.signed_in.append(name)
            self._say("235 2.7.0 ok")
        else:
            self._say("535 5.7.8 Username and Password not accepted")

    def _read_message(self) -> None:
        lines = []
        while (line := self.rfile.readline()) and line != b".\r\n":
            lines.append(line[1:] if line.startswith(b"..") else line)
        message = message_from_bytes(b"".join(lines), policy=policy.default)
        self.server.on_message(message)
        self.server.messages.append(message)


def wait_until_sent() -> None:
    """Wait for the thread that sends the emails to guests."""
    from app.services.email import _outbox

    if thread := _outbox._thread:
        thread.join(30)
        assert not thread.is_alive()


@contextlib.contextmanager
def fake_smtp():
    server = FakeSMTP()
    try:
        yield server
    finally:
        server.close()


def text_of(message: EmailMessage) -> str:
    part = message.get_body(("plain",))
    assert part is not None
    return part.get_content()


def html_of(message: EmailMessage) -> str:
    part = message.get_body(("html",))
    assert part is not None
    return part.get_content()


def self_signed_context(
    folder: Path, *, host_name: str | None = None, expired: bool = False
) -> ssl.SSLContext:
    """A server context with a new certificate that no authority signed.

    The certificate is for HOST, or for *host_name*. A client that has the
    file ``mail.pem`` of *folder* as its list of authorities trusts it.
    """
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, HOST)])
    now = datetime.datetime.now(datetime.UTC)
    end = now - datetime.timedelta(hours=1) if expired else now + datetime.timedelta(1)
    valid_for = (
        x509.DNSName(host_name)
        if host_name
        else x509.IPAddress(ipaddress.ip_address(HOST))
    )
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(end)
        .add_extension(x509.SubjectAlternativeName([valid_for]), critical=False)
        .sign(key, hashes.SHA256())
    )
    file = folder / "mail.pem"
    file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + certificate.public_bytes(serialization.Encoding.PEM)
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(file)
    return context
