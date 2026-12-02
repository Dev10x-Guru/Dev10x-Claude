#!/usr/bin/env bash
# Create a git worktree, optionally from a base ref and/or a different
# repo root.
#
# Usage: create-worktree.sh <worktree-path> <branch-name> [base-ref] [repo-root]
#   worktree-path: absolute path for the new worktree
#   branch-name:   new branch to create (e.g. user/TICKET-123/feature-description)
#   base-ref:      optional; start-point for the new branch (e.g. origin/develop);
#                  defaults to repo-root's current HEAD when omitted
#   repo-root:     optional; defaults to current working directory's git root
#                  useful when running from a different directory, e.g.:
#                  create-worktree.sh /work/myproject/.worktrees/myproject-1 \
#                    user/TICKET-123/feature origin/develop /work/myproject/myproject

set -euo pipefail

USAGE="Usage: create-worktree.sh <worktree-path> <branch-name> [base-ref] [repo-root]"
WORKTREE_PATH="${1:?$USAGE}"
BRANCH_NAME="${2:?$USAGE}"
BASE_REF="${3:-}"
REPO_ROOT="${4:-}"

GIT_ARGS=(worktree add "$WORKTREE_PATH" -b "$BRANCH_NAME")
if [ -n "$BASE_REF" ]; then
    GIT_ARGS+=("$BASE_REF")
fi

if [ -n "$REPO_ROOT" ]; then
    git -C "$REPO_ROOT" "${GIT_ARGS[@]}"
else
    git "${GIT_ARGS[@]}"
fi

# GH-2032: a fresh worktree's tracked files belong to its commit. A
# post-checkout hook installed from a pre-GH-1299 template copies the main
# checkout's .claude/ over them, rolling tracked rules back whenever that
# checkout lags the new branch. Undo it and name the hook to refresh.
#
# The restore discards changes, so it runs only on a tree proven to be the
# one just created. `worktree add` resolved a relative path against
# REPO_ROOT, not against this script's CWD, which may be another checkout.
case "$WORKTREE_PATH" in
    /*) TARGET="$WORKTREE_PATH" ;;
    *) TARGET="${REPO_ROOT:-.}/$WORKTREE_PATH" ;;
esac
TARGET=$(cd "$TARGET" 2>/dev/null && pwd -P) || TARGET=""
TOPLEVEL=""
CURRENT=""
if [ -n "$TARGET" ]; then
    TOPLEVEL=$(git -C "$TARGET" rev-parse --show-toplevel 2>/dev/null) || TOPLEVEL=""
    CURRENT=$(git -C "$TARGET" rev-parse --abbrev-ref HEAD 2>/dev/null) || CURRENT=""
fi
if [ -z "$TARGET" ] || [ "$TOPLEVEL" != "$TARGET" ] || [ "$CURRENT" != "$BRANCH_NAME" ]; then
    echo "warning: could not confirm $WORKTREE_PATH is the new worktree on" \
        "$BRANCH_NAME; skipped the tracked-file check (GH-2032)." >&2
    exit 0
fi

CHANGED=$(git -C "$TARGET" diff HEAD --name-only)
if [ -n "$CHANGED" ]; then
    HOOK=$(git -C "$TARGET" rev-parse --path-format=absolute \
        --git-path hooks/post-checkout)
    git -C "$TARGET" checkout HEAD -- :/
    echo "restored_tracked_files=$(printf '%s' "$CHANGED" | paste -sd, -)"
    echo "stale_post_checkout_hook=$HOOK"
    {
        echo "warning: restored tracked files a post-checkout hook changed (GH-2032):"
        printf '%s\n' "$CHANGED" | sed 's/^/  /'
        echo "Refresh $HOOK from the git-worktree skill's templates/ (GH-1299)."
    } >&2
fi
