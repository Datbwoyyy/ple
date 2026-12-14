"""Pre-builds the PLE kit builder image and task images for a sandboxed dev box.

Local dev only (not used by the evaluator). In a cloud sandbox whose outbound
HTTPS is re-terminated by a proxy, Docker builds must trust the proxy CA. This
builds each image from a temporary copy of its build context with the CA added,
and tags it with exactly the tag the kit / eval/run.py compute from the
*unmodified* sources, so they reuse it instead of building it themselves.

Usage (from the ple checkout):
  uv run python ../ple-harness/devtools/prebuild_images.py [--tasks-root DIR] [task ...]
"""
import argparse
import hashlib
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

PLE = pathlib.Path.cwd()
sys.path.insert(0, str(PLE))
sys.path.insert(0, str(PLE / "eval"))

from kit import build as kbuild  # noqa: E402
from kit import stack  # noqa: E402
import run as evalrun  # noqa: E402

CA_BUNDLE = pathlib.Path("/root/.ccr/ca-bundle.crt")
PROXY_CA = pathlib.Path("/root/.ccr/agent-proxy-ca.crt")
B = "/etc/ccr-ca-bundle.crt"
INJECT = f"""
COPY ccr-ca-bundle.crt {B}
COPY ccr-proxy-ca.crt /usr/local/share/ca-certificates/ccr-proxy-ca.crt
ENV SSL_CERT_FILE={B} REQUESTS_CA_BUNDLE={B} PIP_CERT={B} CURL_CA_BUNDLE={B} GIT_SSL_CAINFO={B} NODE_EXTRA_CA_CERTS={B}
RUN mkdir -p /etc/apt/apt.conf.d && echo 'Acquire::https::CAInfo "{B}";' > /etc/apt/apt.conf.d/99ccr-ca
"""


def patched_context(src: pathlib.Path) -> pathlib.Path:
  tmp = pathlib.Path(tempfile.mkdtemp(prefix="plectx-"))
  ctx = tmp / "ctx"
  shutil.copytree(src, ctx, symlinks=True)
  shutil.copy(CA_BUNDLE, ctx / "ccr-ca-bundle.crt")
  shutil.copy(PROXY_CA, ctx / "ccr-proxy-ca.crt")
  df = ctx / "Dockerfile"
  out = []
  for line in df.read_text().splitlines():
    out.append(line)
    if re.match(r"^\s*FROM\s", line, re.I):
      out.append(INJECT)
  df.write_text("\n".join(out) + "\n")
  di = ctx / ".dockerignore"
  if di.exists():  # make sure the CA files are not ignored
    di.write_text(di.read_text() + "\n!ccr-ca-bundle.crt\n!ccr-proxy-ca.crt\n")
  return ctx


def cleanup(ctx: pathlib.Path) -> None:
  """Removes the temporary context and the build cache (it fills small disks)."""
  shutil.rmtree(ctx.parent, ignore_errors=True)
  subprocess.run(["docker", "builder", "prune", "-af"], capture_output=True)


def exists(tag: str) -> bool:
  return subprocess.run(["docker", "image", "inspect", tag], capture_output=True).returncode == 0


def build(ctx: pathlib.Path, tag: str, env=None) -> bool:
  print(f"building {tag} ...", flush=True)
  r = subprocess.run(["docker", "build", "-q", "-t", tag, str(ctx)], capture_output=True, text=True, env=env)
  if r.returncode:
    print(r.stdout[-3000:], r.stderr[-3000:], file=sys.stderr)
    return False
  return True


def builder():
  env = stack.build_env()
  recipe = (kbuild.BUILDER_DIR / "Dockerfile").read_bytes() + env["DOCKER_DEFAULT_PLATFORM"].encode()
  tag = f"{stack.BUILDER_REPO}:{hashlib.sha256(recipe).hexdigest()[:16]}"
  if exists(tag):
    print(f"ok (cached) {tag}")
    return True
  ctx = patched_context(kbuild.BUILDER_DIR)
  try:
    return build(ctx, tag, env)
  finally:
    cleanup(ctx)


def task(task_dir: pathlib.Path) -> bool:
  env_dir = task_dir / "environment"
  tag = f"plebench-task-{task_dir.name}:{evalrun.tree_sha256(env_dir)[:20]}"
  if exists(tag):
    print(f"ok (cached) {tag}")
    return True
  ctx = patched_context(env_dir)
  try:
    return build(ctx, tag)
  finally:
    cleanup(ctx)


def main():
  ap = argparse.ArgumentParser()
  ap.add_argument("--tasks-root", default="/home/user/ple-tasks/tasks")
  ap.add_argument("--no-builder", action="store_true")
  ap.add_argument("tasks", nargs="*")
  a = ap.parse_args()
  ok = True
  if not a.no_builder:
    ok &= builder()
  root = pathlib.Path(a.tasks_root)
  names = a.tasks or sorted(p.name for p in root.iterdir() if (p / "environment/Dockerfile").exists())
  failed = [n for n in names if not task(root / n)]
  print(f"done: {len(names) - len(failed)}/{len(names)} task images; failed: {failed}")
  sys.exit(0 if ok and not failed else 1)


if __name__ == "__main__":
  main()
