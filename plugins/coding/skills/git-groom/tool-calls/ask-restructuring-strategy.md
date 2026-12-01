# Decision Gate: Restructuring Strategy

```
AskUserQuestion(questions=[{
    question: "Which restructuring strategy for N commits?",
    header: "Strategy",
    options: [
        {label: "Fixup (Recommended)",
         description: "Small targeted fixes to specific commits",
         preview: "Phase 0a kept no human-round fixup:\n  git autosquash-develop\nPhase 0a kept some:\n  rebase_groom, kept fixups stay as pick"},
        {label: "Full restructure",
         description: "Reset all commits, rebuild from scratch",
         preview: "git reset --soft <base>\ngit reset HEAD\ngit add -p"},
        {label: "Mass rewrite",
         description: "Non-interactive message rewrite from JSON",
         preview: "mass_rewrite(config_path=rewrite.json)"},
        {label: "Interactive rebase",
         description: "Full manual control over commit order"}
    ],
    multiSelect: false
}])
```

**The `(Recommended)` marker is computed from Phase 1 state, never
fixed** (`.claude/rules/skill-gates.md`). Exactly one option carries it,
and that option is listed first:

| Phase 1 found | Recommended (listed first) |
|---------------|----------------------------|
| Rename-first candidates (GH-1629) | Rename-first split |
| `fixup!` / `squash!` commits, no candidates | Fixup |
| Neither | Full restructure |

**Fixup honors Phase 0a (GH-2008).** Choosing **Fixup** squashes only
the fixups Phase 0a left squashable. When it kept a human-round
fixup, run the `rebase_groom` sequence from
`references/fixup-source.md` — never `--autosquash`, which would squash
the kept ones too. Say in the question how many fixups are kept.

The block above shows the fixups-present order. When rename-first
candidates exist, put this option first, drop "(Recommended)" from
Fixup, and drop "Interactive rebase" to keep four options ("Other"
still reaches it):

```
        {label: "Rename-first split (Recommended)",
         description: "Pure rename commit first, then the edits — for file moves",
         preview: "exec git mv <old> <new> && git commit -F <rename-msg>\nexec git read-tree -u --reset <C> && git commit -C <C>"}
```
