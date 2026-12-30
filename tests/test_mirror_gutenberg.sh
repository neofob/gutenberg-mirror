#!/usr/bin/env bash
# Tests for mirror-gutenberg.sh --english-only (and regression: default mode).
# Uses a stub rsync on PATH that logs its arguments and, for --exclude-from,
# snapshots the exclude file contents into the log. No network needed.
set -uo pipefail

SCRIPT="$(cd "$(dirname "$0")/.." && pwd)/mirror-gutenberg.sh"
ROOT="$(mktemp -d)"
trap 'rm -rf "$ROOT"' EXIT

PASS=0; FAIL=0
check() { # check <description> <condition...>
    local desc="$1"; shift
    if "$@" >/dev/null 2>&1; then echo "PASS: $desc"; PASS=$((PASS+1));
    else echo "FAIL: $desc"; FAIL=$((FAIL+1)); fi
}

# --- Fixture catalog: plain CSV, as pg_catalog.csv --------------------------
cat > "$ROOT/catalog.csv" <<'CSV'
Text#,Type,Issued,Title,Language,Authors,Subjects,LoCC,Bookshelves
1,Text,1971-12-01,Declaration,en,Jefferson,History,E201,Politics
1342,Text,1998-01-01,Shelley Poems,en,Shelley,Poetry,PR,Poetry
417,Text,1999-01-01,Luther,de; en,Luther,Religion,BX,Religion
13000,Text,2000-01-01,Livre Francais,fr,Doe,Novel,F,Novels
5,Text,1972-01-01,Non English Five,fr,Doe,History,F,History
12,Text,1973-01-01,Non English Twelve,de,Doe,History,F,History
999,Text,1974-01-01,Non English Nine Hundred,es,Doe,History,F,History
2600,Text,1975-01-01,Middle English Text,enm,Chaucer,Poetry,PR,Poetry
777,Text,1976-01-01,Mixed Middle English,fr; enm,Doe,Poetry,PR,Poetry
CSV

# --- Stub rsync --------------------------------------------------------------
mkdir -p "$ROOT/bin"
cat > "$ROOT/bin/rsync" <<'EOF'
#!/usr/bin/env bash
echo "RSYNC-CALLED: $*" >> "$STUB_LOG"
prev=""
for arg in "$@"; do
    if [[ "$prev" = "--exclude-from" ]]; then
        echo "--- exclude-from: $arg ---" >> "$STUB_LOG"
        cat -- "$arg" >> "$STUB_LOG" 2>/dev/null || echo "(unreadable)" >> "$STUB_LOG"
    fi
    prev="$arg"
done
exit 0
EOF
chmod +x "$ROOT/bin/rsync"
export STUB_LOG="$ROOT/calls.log"

run() { # run <label> [script args...]
    local label="$1"; shift
    rm -f "$STUB_LOG"
    PATH="$ROOT/bin:$PATH" "$SCRIPT" "$@" >"$ROOT/$label.out" 2>&1
    echo "$?"
}

# 1. English-only: exclude files contain exactly the non-English IDs,
#    in main-collection digit-hierarchy form and generated <id>/ form.
rc=$(run en "$ROOT/dest" --english-only --catalog-file "$ROOT/catalog.csv")
check "english-only exits 0" test "$rc" = 0
check "main excludes 1/3/0/0/13000/ (5-digit id)" grep -qx '1/3/0/0/13000/' "$STUB_LOG"
check "generated excludes 13000/" grep -qx '13000/' "$STUB_LOG"
check "main excludes 1/12/ (2-digit id)" grep -qx '1/12/' "$STUB_LOG"
check "generated excludes 12/" grep -qx '12/' "$STUB_LOG"
check "main excludes 5/ (1-digit id)" grep -qx '5/' "$STUB_LOG"
check "main excludes 9/9/999/" grep -qx '9/9/999/' "$STUB_LOG"
check "enm (Middle English) excluded: generated 2600/" grep -qx '2600/' "$STUB_LOG"
check "multilingual fr;enm book 777 excluded: main 7/7/777/" grep -qx '7/7/777/' "$STUB_LOG"
check "kept en book 1342 not excluded" bash -c "! grep -qx '1342/' '$STUB_LOG' && ! grep -qx '1/3/4/1342/' '$STUB_LOG'"
check "kept multilingual de;en book 417 not excluded" bash -c "! grep -qx '417/' '$STUB_LOG' && ! grep -qx '4/1/7/417/' '$STUB_LOG'"
check "both collections use --exclude-from" bash -c "test \$(grep -c -- '--- exclude-from:' '$STUB_LOG') -eq 2"
check "--delete-excluded present with --delete" grep -q -- '--delete-excluded' "$STUB_LOG"

# 2. --no-delete: no --delete-excluded, no --delete.
rc=$(run ennodelete "$ROOT/dest" --english-only --no-delete --catalog-file "$ROOT/catalog.csv")
check "english-only --no-delete exits 0" test "$rc" = 0
check "no --delete-excluded with --no-delete" bash -c "! grep -q -- '--delete-excluded' '$STUB_LOG'"
check "no --delete with --no-delete" bash -c "! grep -q -- '--delete' '$STUB_LOG'"

# 3. Default (no flag): no exclude-from, no --delete-excluded.
rc=$(run plain "$ROOT/dest")
check "default mode exits 0" test "$rc" = 0
check "default mode uses no --exclude-from" bash -c "! grep -q -- 'exclude-from' '$STUB_LOG'"
check "default mode uses no --delete-excluded" bash -c "! grep -q -- '--delete-excluded' '$STUB_LOG'"

# 4. Fail closed: missing catalog file -> nonzero exit, rsync never called.
rc=$(run badcatalog "$ROOT/dest" --english-only --catalog-file "$ROOT/nope.csv")
check "missing catalog exits nonzero" test "$rc" != 0
check "missing catalog: rsync not called" test ! -e "$STUB_LOG"

# 5. Fail closed: catalog with no usable rows.
printf 'Text#,Language\n' > "$ROOT/empty.csv"
rc=$(run emptycatalog "$ROOT/dest" --english-only --catalog-file "$ROOT/empty.csv")
check "empty catalog exits nonzero" test "$rc" != 0
check "empty catalog: rsync not called" test ! -e "$STUB_LOG"

# 6. --print-cron propagates --english-only.
"$SCRIPT" --print-cron --english-only "$ROOT/dest" > "$ROOT/cron.out" 2>&1
check "print-cron includes --english-only" grep -q -- '--english-only' "$ROOT/cron.out"

# 7. --include-middle-english keeps enm books alongside en (both flags).
rc=$(run enme "$ROOT/dest" --english-only --include-middle-english --catalog-file "$ROOT/catalog.csv")
check "english-only + include-middle-english exits 0" test "$rc" = 0
check "enm book 2600 kept (generated)" bash -c "! grep -qx '2600/' '$STUB_LOG'"
check "enm book 2600 kept (main)" bash -c "! grep -qx '2/6/2600/' '$STUB_LOG'"
check "multilingual fr;enm book 777 kept (main)" bash -c "! grep -qx '7/7/777/' '$STUB_LOG'"
check "non-English fr book 13000 still excluded" grep -qx '1/3/0/0/13000/' "$STUB_LOG"
check "en book 1342 still kept" bash -c "! grep -qx '1342/' '$STUB_LOG'"

# 8. --include-middle-english alone implies English-only filtering
#    (it does not mean "all books plus Middle English").
rc=$(run enmalone "$ROOT/dest" --include-middle-english --catalog-file "$ROOT/catalog.csv")
check "include-middle-english alone exits 0" test "$rc" = 0
check "include-middle-english alone uses --exclude-from" grep -q -- 'exclude-from' "$STUB_LOG"
check "include-middle-english alone excludes fr book 13000" grep -qx '13000/' "$STUB_LOG"
check "include-middle-english alone keeps enm 2600" bash -c "! grep -qx '2600/' '$STUB_LOG'"

# 9. --print-cron propagates --include-middle-english (and --english-only).
"$SCRIPT" --print-cron --english-only --include-middle-english "$ROOT/dest" > "$ROOT/cron2.out" 2>&1
check "print-cron includes --include-middle-english" grep -q -- '--include-middle-english' "$ROOT/cron2.out"

echo
echo "passed=$PASS failed=$FAIL"
[[ "$FAIL" -eq 0 ]]
