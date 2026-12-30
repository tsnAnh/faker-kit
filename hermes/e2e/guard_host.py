from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path


class Context:
    def register_hook(self, *_: object) -> None:
        pass

    def register_middleware(self, *_: object) -> None:
        pass


def serve(root: Path) -> None:
    loaded: dict[str, object] = {}
    for line in sys.stdin:
        profile, folder = json.loads(line)
        if profile not in loaded:
            os.environ["HERMES_HOME"] = str(root / "profiles" / profile)
            name = f"guard_of_{len(loaded)}"
            spec = importlib.util.spec_from_file_location(name, Path(folder) / "__init__.py", submodule_search_locations=[folder])
            assert spec and spec.loader
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            module.register(Context())
            loaded[profile] = module
        print("loaded", flush=True)


class Gateway:
    def __init__(self, root: Path, env: dict[str, str]) -> None:
        self.root = root
        self.process = subprocess.Popen([sys.executable, "-B", __file__, str(root)], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        root.mkdir(parents=True, exist_ok=True)
        (root / "gateway.pid").write_text(json.dumps({"pid": self.process.pid}))

    def load(self, profile: str, folder: Path | None = None) -> None:
        assert self.process.stdin and self.process.stdout
        self.process.stdin.write(json.dumps([profile, str(folder or self.root / "profiles" / profile / "plugins" / "faker_kit_guard")]) + "\n")
        self.process.stdin.flush()
        assert self.process.stdout.readline().strip() == "loaded"

    def alive(self) -> bool:
        return self.process.poll() is None

    def stop(self) -> None:
        if self.process.stdin:
            self.process.stdin.close()
        self.process.wait(timeout=30)
        (self.root / "gateway.pid").unlink(missing_ok=True)


@contextlib.contextmanager
def gateway(root: Path, env: dict[str, str]) -> Iterator[Gateway]:
    box = Gateway(root, env)
    try:
        yield box
    finally:
        box.stop()


def changed_guard(source: Path, into: Path) -> Path:
    shutil.rmtree(into, ignore_errors=True)
    shutil.copytree(source, into, ignore=shutil.ignore_patterns("__pycache__"))
    with (into / "cards.py").open("a") as out:
        out.write("\nEARLIER_GUARD = True\n")
    return into


if __name__ == "__main__":
    serve(Path(sys.argv[1]))
