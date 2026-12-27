import re
from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parents[1] / "Dockerfile"


def test_dockerfile_sets_default_bind_port_for_runtime_and_healthcheck():
    dockerfile = DOCKERFILE.read_text()

    assert "ENV HOST=0.0.0.0" in dockerfile
    assert "ENV PORT=5690" in dockerfile
    assert "http://localhost:${PORT:-5690}/health" in dockerfile


def test_runtime_image_does_not_ship_node_modules():
    # Join the continuation lines, so that each instruction is on one line.
    instructions = re.sub(r"\\\n\s*", " ", DOCKERFILE.read_text())
    dockerignore = (DOCKERFILE.parent / ".dockerignore").read_text().splitlines()

    # The RUN instruction that builds the assets also removes node_modules ...
    assert re.search(
        r"^RUN .*npm --prefix app/static/? run build\b.*"
        r"&&\s*rm -rf app/static/node_modules\b",
        instructions,
        re.MULTILINE,
    )
    # ... and the build context never contains a local node_modules.
    assert "**/node_modules" in dockerignore


def test_runtime_image_ships_the_built_static_files():
    # The builder stage runs "npm run build": copy-assets.js copies the fonts
    # and the vendor scripts from node_modules to app/static. The runtime
    # stage must take app/ from the builder stage.
    instructions = re.sub(r"\\\n\s*", " ", DOCKERFILE.read_text())
    builder_stage = instructions.split(" AS builder\n", 1)[1].split("\nFROM ", 1)[0]

    assert re.search(
        r"^RUN .*npm --prefix app/static/? run build\b", builder_stage, re.MULTILINE
    )
    assert re.search(
        r"^COPY .*--from=builder /app/app /app/app$", instructions, re.MULTILINE
    )


def test_runtime_image_does_not_ship_static_build_inputs():
    # Flask serves everything under app/static/. The build inputs are not
    # needed at run time, and package-lock.json lists exact versions.
    instructions = re.sub(r"\\\n\s*", " ", DOCKERFILE.read_text())
    build = re.search(
        r"^RUN .*npm --prefix app/static/? run build\b.*$", instructions, re.MULTILINE
    )
    assert build

    for path in (
        "app/static/package.json",
        "app/static/package-lock.json",
        "app/static/copy-assets.js",
        "app/static/watch-tailwind.sh",
        "app/static/src",
    ):
        assert re.search(
            r"rm -rf [^&]*" + re.escape(path) + r"(\s|$)", build.group(0)
        ), path


def test_builds_leave_out_fuzzy_translations():
    # A fuzzy entry is an automatic guess that no translator checked. The
    # flag showed "Never" for "Servers" (GitHub #1042).
    root = DOCKERFILE.parent
    dockerfile = re.search(r"^RUN .*pybabel compile.*$", DOCKERFILE.read_text(), re.M)
    dev = re.search(
        r"^.*\"pybabel\", \"compile\".*$", (root / "dev.py").read_text(), re.M
    )
    assert dockerfile
    assert dev

    for command in (dockerfile.group(0), dev.group(0)):
        words = re.findall(r"[\w./-]+", command)
        assert not {"-f", "--use-fuzzy"} & set(words), command
