#!/usr/bin/env bash
# One-command setup + end-to-end run for Ubuntu 22.04/24.04 (x86_64). Run from anywhere:
#     bash scripts/setup_eda_env.sh                 # install everything, then test + benchmarks + Sky130 P&R/STA
#     bash scripts/setup_eda_env.sh --skip-ppa      # skip the long LibreLane/PDK part
#     bash scripts/setup_eda_env.sh --install-only  # no test runs
# Needs internet, sudo (only for missing apt packages / Docker) and about 25 GB free disk.
# It downloads third-party software (Miniforge, conda-forge, PyPI, Docker images, Sky130 PDK, Berkeley ABC).
set -Eeuo pipefail

ENV_NAME=${ENV_NAME:-evohdl-eda}
LIBRELANE_VERSION=${LIBRELANE_VERSION:-3.0.17}
LIBRELANE_IMAGE=${LIBRELANE_IMAGE:-ghcr.io/librelane/librelane:$LIBRELANE_VERSION}
PDK_ROOT=${PDK_ROOT:-$HOME/.ciel}
REDIS_PORT=${REDIS_PORT:-6390}
SKIP_PPA=0
INSTALL_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --skip-ppa) SKIP_PPA=1 ;;
    --install-only) INSTALL_ONLY=1 ;;
    -h|--help) sed -n '2,7p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$ROOT"
LOGS="$ROOT/logs/setup"
mkdir -p "$LOGS"
say() { printf '\n=== %s ===\n' "$*"; }
die() { echo "ERROR: $*" >&2; exit 1; }
trap 'echo "ERROR: setup stopped at line $LINENO: $BASH_COMMAND" >&2' ERR

[ "$(uname -s)" = Linux ] && [ "$(uname -m)" = x86_64 ] || die "Linux x86_64 is required (on Windows use WSL2 Ubuntu)"
free_gb=$(df -Pk "$HOME" | awk 'NR==2 {print int($4/1048576)}')
[ "$free_gb" -ge 25 ] || echo "WARNING: only ${free_gb} GB free in \$HOME; the full flow needs about 25 GB"

SUDO=""
[ "$(id -u)" -eq 0 ] || SUDO=sudo

say "system packages"
need=()
command -v git  >/dev/null || need+=(git)
command -v curl >/dev/null || need+=(curl ca-certificates)
command -v g++  >/dev/null || need+=(build-essential)
command -v make >/dev/null || need+=(make)
command -v docker >/dev/null || need+=(docker.io)
if [ ${#need[@]} -gt 0 ]; then
  $SUDO apt-get update
  $SUDO apt-get install -y "${need[@]}"
fi

say "Docker"
docker info >/dev/null 2>&1 || $SUDO systemctl start docker 2>/dev/null || $SUDO service docker start 2>/dev/null || true
if ! docker info >/dev/null 2>&1; then
  if $SUDO docker info >/dev/null 2>&1; then
    $SUDO usermod -aG docker "$(id -un)"
    die "your user was added to the 'docker' group. Log out and in again (or run 'newgrp docker'), then re-run this script"
  fi
  die "the Docker daemon is not running"
fi

say "Conda / Mamba"
if ! command -v conda >/dev/null; then
  if [ ! -x "$HOME/miniforge3/bin/conda" ]; then
    curl -fL -o "$LOGS/miniforge.sh" https://github.com/conda-forge/miniforge/releases/latest/download/Miniforge3-Linux-x86_64.sh
    bash "$LOGS/miniforge.sh" -b -p "$HOME/miniforge3"
  fi
  export PATH="$HOME/miniforge3/bin:$PATH"
fi
CONDA_BASE=$(conda info --base)
set +u; . "$CONDA_BASE/etc/profile.d/conda.sh"; set -u
SOLVER=conda
command -v mamba >/dev/null && SOLVER=mamba
if ! conda env list | awk '{print $1}' | grep -qx "$ENV_NAME"; then
  $SOLVER create -y -n "$ENV_NAME" --override-channels -c conda-forge python=3.11 pip
fi
$SOLVER install -y -n "$ENV_NAME" --override-channels -c conda-forge yosys verilator redis-server
set +u; conda activate "$ENV_NAME"; set -u

say "Python packages"
python -m pip install -r config/requirements.txt -r api/requirements.txt pytest "librelane==$LIBRELANE_VERSION" \
  "celery==5.6.3" "kombu==5.6.2" "redis==5.2.1"
python -m pip install -e .

say "Berkeley ABC"
if ! command -v abc >/dev/null && ! command -v yosys-abc >/dev/null; then
  [ -d "$HOME/.cache/berkeley-abc" ] || git clone --depth 1 https://github.com/berkeley-abc/abc "$HOME/.cache/berkeley-abc"
  make -C "$HOME/.cache/berkeley-abc" -j"$(nproc)" ABC_USE_NO_READLINE=1 >"$LOGS/abc_build.log" 2>&1
  install -m 755 "$HOME/.cache/berkeley-abc/abc" "$CONDA_PREFIX/bin/abc"
fi

say "native kernel"
sh native/build.sh

say "OpenSTA (from the LibreLane image)"
docker pull "$LIBRELANE_IMAGE"
cat > "$CONDA_PREFIX/bin/sta" <<WRAP
#!/bin/sh
# OpenSTA running inside the LibreLane image; the current directory and \$HOME are mounted
exec docker run --rm -i -u "\$(id -u):\$(id -g)" -v "\$HOME:\$HOME" -v "\$PWD:\$PWD" -w "\$PWD" $LIBRELANE_IMAGE sta "\$@"
WRAP
chmod +x "$CONDA_PREFIX/bin/sta"

say "tool versions"
{
  python --version
  yosys -V
  verilator --version
  command -v yosys-abc || command -v abc
  echo exit | sta -no_splash -no_init && echo "sta: starts" || echo "WARNING: standalone sta did not start (LibreLane still runs its own OpenSTA)"
  docker --version
  redis-server --version
  python -m librelane --version | sed -n 1p
} 2>&1 | tee "$LOGS/versions.txt"

if [ "$SKIP_PPA" -eq 0 ]; then
  say "LibreLane smoke test (downloads the Sky130 PDK into $PDK_ROOT)"
  PDK_ROOT="$PDK_ROOT" python -m librelane --docker-no-tty --dockerized --pdk-root "$PDK_ROOT" --smoke-test 2>&1 | tee "$LOGS/smoke.log"
fi

if [ "$INSTALL_ONLY" -eq 1 ]; then
  say "installed. Activate with: conda activate $ENV_NAME"
  exit 0
fi

# ---------------------------------------------------------------- end-to-end run (every step runs even if one fails)
FAILED=()
step() {   # step <name> <command...>
  local name=$1; shift
  say "$name"
  if "$@" 2>&1 | tee "$LOGS/$name.log"; then echo "[PASS] $name"; else echo "[FAIL] $name"; FAILED+=("$name"); fi
}

REDIS_PID=""; WORKER_PID=""
cleanup() {
  [ -z "$WORKER_PID" ] || kill "$WORKER_PID" 2>/dev/null || true
  [ -z "$REDIS_PID" ] || kill "$REDIS_PID" 2>/dev/null || true
}
trap cleanup EXIT

say "temporary Redis + Celery worker for the distributed test"
redis-server --port "$REDIS_PORT" --bind 127.0.0.1 --save "" --appendonly no >"$LOGS/redis.log" 2>&1 &
REDIS_PID=$!
export EVOHDL_REDIS_URL="redis://127.0.0.1:$REDIS_PORT/0"
export EVOHDL_TEST_REDIS_URL="$EVOHDL_REDIS_URL"
sleep 2
kill -0 "$REDIS_PID" 2>/dev/null || die "redis did not start (port $REDIS_PORT busy?); see $LOGS/redis.log"
celery -A api.worker worker --loglevel=info --concurrency=2 >"$LOGS/celery.log" 2>&1 &
WORKER_PID=$!

step pytest python -m pytest -q -rs tests
step real_benchmarks python benchmarks/run_real_benchmarks.py
if [ "$SKIP_PPA" -eq 0 ]; then
  step sky130_ppa python ppa/run_sky130_ppa.py --pdk-root "$PDK_ROOT" --defer-cec
  step post_route_cec python ppa/verify_post_route_cec.py
else
  step sky130_ppa_dry_run python ppa/run_sky130_ppa.py --dry-run --out "$LOGS/ppa_dry_run.json"
fi
step verified_report python scripts/make_verified.py

say "summary (logs in $LOGS)"
if [ ${#FAILED[@]} -eq 0 ]; then
  echo "all steps passed"
  [ "$SKIP_PPA" -eq 0 ] || echo "NOTE: Sky130 place/route/STA was skipped"
else
  echo "failed steps: ${FAILED[*]}"
  exit 1
fi
