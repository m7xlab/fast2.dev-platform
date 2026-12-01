#!/bin/bash
# Build (and optionally upload) fast2dev-dbt-runner to pypi.org.
# Never writes a token to disk. Password must come from TWINE_PASSWORD.

set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

print_status() { echo -e "${BLUE}[INFO]${NC} $1"; }
print_success() { echo -e "${GREEN}[SUCCESS]${NC} $1"; }
print_warning() { echo -e "${YELLOW}[WARNING]${NC} $1"; }
print_error() { echo -e "${RED}[ERROR]${NC} $1"; }

UPLOAD=0
if [[ "${1:-}" == "--upload" ]]; then
    UPLOAD=1
fi

if [[ ! -f "pyproject.toml" ]]; then
    print_error "pyproject.toml not found. Run this script from services/dbt/workflow-runner."
    exit 1
fi

if [[ ! -f "README.md" || ! -f "LICENSE" || ! -f "CHANGELOG.md" ]]; then
    print_error "README.md, LICENSE, or CHANGELOG.md is missing."
    exit 1
fi

print_status "Installing/upgrading build tools (build, twine)..."
python3 -m pip install --upgrade build twine

print_status "Cleaning previous builds..."
rm -rf build/ dist/ ./*.egg-info

print_status "Building sdist and wheel..."
python3 -m build

print_status "Checking artifacts with twine..."
python3 -m twine check dist/*

print_success "Artifacts:"
ls -la dist/

if [[ "${UPLOAD}" -ne 1 ]]; then
    print_warning "Build only. Pass --upload to publish to pypi.org."
    print_status "When ready: TWINE_USERNAME=__token__ TWINE_PASSWORD=… $0 --upload"
    exit 0
fi

if [[ "${TWINE_USERNAME:-}" != "__token__" ]]; then
    print_error "Set TWINE_USERNAME=__token__ (literal). Do not use a PyPI username."
    exit 1
fi

if [[ -z "${TWINE_PASSWORD:-}" ]]; then
    print_error "Set TWINE_PASSWORD to a PyPI API token. Do not write the token to a file."
    exit 1
fi

print_warning "Uploading dist/* to pypi.org as fast2dev-dbt-runner"
python3 -m twine upload --repository pypi dist/*
print_success "Upload finished. Package URL: https://pypi.org/project/fast2dev-dbt-runner/"
