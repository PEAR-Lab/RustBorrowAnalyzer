#!/usr/bin/env bash
# nll_lifetime.sh — run rustc to extract NLL facts + MIR spans and summarize lifetimes.

set -euo pipefail

# -----------------------
# Defaults (override via env or flags)
# -----------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CRATE_DIR="${CRATE_DIR:-$(pwd)}"
FACTS_DIR="${FACTS_DIR:-$CRATE_DIR/nll-facts}"
MIR_DIR="${MIR_DIR:-$CRATE_DIR/mir_dump}"
TOOLCHAIN="${TOOLCHAIN:-nightly}"
SUMMARIZER="${SUMMARIZER:-$SCRIPT_DIR/summarize_lifetimes_by_source.py}"
TMP_HAS_BB="${TMP_HAS_BB:-/tmp/nll_has_bb.txt}"
TMP_HAS_SPANS="${TMP_HAS_SPANS:-/tmp/nll_has_spans.txt}"

RUSTC_FACTS_FLAGS=(
  -Z nll-facts
  -Z "nll-facts-dir=$FACTS_DIR"
  -Z no-link
)

RUSTC_MIR_FLAGS=(
  -Z dump-mir=all
  -Z "dump-mir-dir=$MIR_DIR"
  -Z mir-include-spans=yes
  -Z no-link
)

usage() {
  cat <<EOF
Usage: $(basename "$0") [options]

Options:
  --crate-dir DIR        Crate root directory (default: $CRATE_DIR)
  --facts-dir DIR        Output dir for NLL facts (default: $FACTS_DIR)
  --mir-dir DIR          Output dir for MIR dumps (default: $MIR_DIR)
  --toolchain NAME       Rustup toolchain to use (default: $TOOLCHAIN)
  --summarizer PATH      Path to summarize_lifetimes_by_source.py (default: $SUMMARIZER)
  --skip-summary         Skip running the Python summarizer
  --no-clean             Keep any existing facts/MIR output directories
  -h, --help             Show this help and exit

Environment overrides:
  CRATE_DIR, FACTS_DIR, MIR_DIR, TOOLCHAIN, SUMMARIZER, TMP_HAS_BB, TMP_HAS_SPANS
EOF
}

info() { printf '[info] %s\n' "$*"; }
warn() { printf '[warn] %s\n' "$*"; }
die()  { printf '[err] %s\n' "$*"; exit 1; }

SKIP_SUMMARY=0
DO_CLEAN=1
FACTS_FAILED=0
MIR_FAILED=0

# -----------------------
# Parse flags
# -----------------------
while [[ $# -gt 0 ]]; do
  case "$1" in
    --crate-dir) CRATE_DIR="$2"; shift 2 ;;
    --facts-dir) FACTS_DIR="$2"; shift 2 ;;
    --mir-dir) MIR_DIR="$2"; shift 2 ;;
    --toolchain) TOOLCHAIN="$2"; shift 2 ;;
    --summarizer) SUMMARIZER="$2"; shift 2 ;;
    --skip-summary) SKIP_SUMMARY=1; shift ;;
    --no-clean) DO_CLEAN=0; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 1 ;;
  esac
done

cd "$CRATE_DIR"

# -----------------------
# Checks
# -----------------------
command -v cargo >/dev/null 2>&1 || die "cargo not found in PATH"
if ! command -v rustup >/dev/null 2>&1; then
  warn "rustup not found; assuming the desired toolchain is already active"
fi
command -v python3 >/dev/null 2>&1 || die "python3 not found in PATH"

# -----------------------
# Clean outputs
# -----------------------
if [[ $DO_CLEAN -eq 1 ]]; then
  info "Cleaning output directories"
  rm -rf "$FACTS_DIR" "$MIR_DIR"
fi
mkdir -p "$FACTS_DIR" "$MIR_DIR"

# -----------------------
# Step 1: NLL facts
# -----------------------
info "Generating NLL facts -> $FACTS_DIR"
if ! cargo +"$TOOLCHAIN" rustc -- "${RUSTC_FACTS_FLAGS[@]}"; then
  warn "cargo rustc (facts) returned a non-zero status; keeping any emitted facts and continuing"
  FACTS_FAILED=1
fi

# -----------------------
# Step 2: MIR dumps with spans
# -----------------------
info "Dumping MIR with spans -> $MIR_DIR"
if ! cargo +"$TOOLCHAIN" rustc -- "${RUSTC_MIR_FLAGS[@]}"; then
  warn "cargo rustc (MIR dump) returned a non-zero status; inspecting dump directory anyway"
  MIR_FAILED=1
fi

# -----------------------
# Step 3: Identify MIR dumps that contain bb labels and spans
# -----------------------
info "Selecting MIR dumps that contain basic blocks and spans"
: > "$TMP_HAS_BB"
: > "$TMP_HAS_SPANS"

if command -v rg >/dev/null 2>&1; then
  rg --files-with-matches 'bb[0-9]+:' "$MIR_DIR" > "$TMP_HAS_BB" || true
else
  grep -R -l -E 'bb[0-9]+:' "$MIR_DIR" > "$TMP_HAS_BB" || true
fi

while IFS= read -r file; do
  [[ -f "$file" ]] || continue
  if grep -q -E ' at .*:[0-9]+:[0-9]+' "$file"; then
    printf '%s\n' "$file" >> "$TMP_HAS_SPANS"
  fi
done < "$TMP_HAS_BB"

if [[ -s "$TMP_HAS_SPANS" ]]; then
  count=$(wc -l < "$TMP_HAS_SPANS" | tr -d '[:space:]')
  info "Found $count MIR dumps with spans (showing up to 10):"
  sed -n '1,10p' "$TMP_HAS_SPANS"
else
  warn "No MIR dumps with spans detected; summarizer may map 0 points"
fi

# -----------------------
# Step 4: Summarize (optional)
# -----------------------
if [[ $SKIP_SUMMARY -eq 0 ]]; then
  [[ -f "$SUMMARIZER" ]] || die "Summarizer not found at $SUMMARIZER"
  info "Running summarizer"
  python3 "$SUMMARIZER" --facts-root "$FACTS_DIR" --mir-dir "$MIR_DIR" --csv
  info "Summary complete; per-function CSVs (if emitted) live under $FACTS_DIR"
else
  info "Skipping summarizer (per --skip-summary)"
fi

info "All steps complete."
if [[ $FACTS_FAILED -ne 0 || $MIR_FAILED -ne 0 ]]; then
  warn "One or more cargo rustc invocations failed; outputs may be incomplete (script exit code reflects failure)"
  exit 1
fi
