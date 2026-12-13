#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")/.."

workspace_id() {
    printf '%s' "$(pwd -P)" | sha256sum | cut -d ' ' -f 1
}

if [[ ${1:-} == --workspace-id ]]; then
    workspace_id
    exit
fi

if ! command -v python3 >/dev/null; then
    echo 'Install python3 and python3-venv in Ubuntu. See README.md.' >&2
    exit 1
fi

exec 9>.setup.lock
flock 9

# Keep dependency writes on the Linux filesystem for workspaces on Windows drives.
if [[ $(pwd -P) == /mnt/[a-z]/* && ! -e .venv && ! -L .venv ]]; then
    venv_dir="${XDG_DATA_HOME:-$HOME/.local/share}/applier/venvs/$(workspace_id)"
    mkdir -p -- "$venv_dir"
    if ! ln -s -- "$venv_dir" .venv; then
        echo 'A WSL virtual environment link could not be created. Installing in the workspace instead.' >&2
    fi
fi

if [[ ! -x .venv/bin/python || ! -x .venv/bin/pip ]]; then
    echo 'Creating the Applier Python environment...'
    venv_path=$(realpath -m -- .venv)
    python3 -m venv "$venv_path" || {
        echo 'The virtual environment failed to initialize. Install python3-venv in Ubuntu and retry.' >&2
        exit 1
    }
fi

requirements_hash=$(sha256sum requirements.txt | cut -d ' ' -f 1)
stamp=.venv/.applier-requirements
if [[ ! -f $stamp || $(<"$stamp") != "$requirements_hash" ]]; then
    echo 'Installing Applier Python dependencies...'
    .venv/bin/python -m pip install --no-compile -r requirements.txt
    .venv/bin/python -m pip check
    printf '%s\n' "$requirements_hash" > "$stamp"
fi

for path in candidate_config.json profile.md scripts/screening_answers.json; do
    if [[ ! -e $path ]]; then
        cp --update=none -- "${path%.*}.example.${path##*.}" "$path"
    fi
done

mkdir -p applications candidate_source data logs
if ! command -v pdflatex >/dev/null; then
    echo 'PDF cover letter compilation needs TeX Live. See README.md for Ubuntu packages.' >&2
fi
