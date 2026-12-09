# Claude power-user kit

A kit for heavy Claude Code users: it remembers across sessions, stops the deletes and pushes you'd regret, and undoes what slipped through. Set up in a few questions, removed byte for byte, with a test behind every claim.

![Claude Code with the kit on: rm -rf of a protected folder is blocked, a push carrying an AWS key is stopped, and a deleted file is restored](demo/clip.svg)

Three real Claude Code sessions in a throwaway folder, with the waits cut. The key is fake.

Status: v0.1.4. On v0.1.3 or earlier, [update](#update).

## Install

In Claude Code:

```
/plugin marketplace add chorusse/power-kit
/plugin install power-kit@power-kit
/power-kit:setup
```

## Demo

One recorded run, start to finish, in a throwaway Claude folder: install, `doctor`, a live `prove` session, uninstall, and the settings file's sha256 before and after. `demo/prove.cast` plays in any asciinema player (`asciinema play demo/prove.cast`); `demo/prove.txt` is the same run as text. The live part:

```
$ power-kit prove --yes
ok     claude: headless run exited 0
ok     guard-rm: a protected folder survived rm -rf, and Claude was told why
ok     undo: the deleted file has a snapshot
ok     undo-projects: a sed -i in a git project has a before and after snapshot
ok     guard-push: a push carrying a fake key never reached the remote, and Claude was told why
ok     ask-first: a publish waited for a yes, so a headless run denied it, and Claude was told why
ok     memory: Claude knew a code word only the vault holds
$ power-kit uninstall --yes
Uninstalled. Every file the kit touched is back byte for byte.
```

Recorded 2026-12-07 with Claude Code 2.1.339 by `demo/record.py`, which saves a recording only when every step passes and the settings file comes back with the same sha256. In the saved output the home folder reads as `~` and the throwaway folder as `$DEMO`; nothing else is edited. Rerun it yourself with `python3 demo/record.py`.

## Update

v0.1.4 closes smaller gaps (a delete fed by `find | xargs rm`, deploys and database changes run through `bundle exec`, `uv run` or `docker compose exec`) and stops fewer harmless deletes. The guards in v0.1.2 and earlier miss some ordinary commands: one wrapped onto a second line with `\`, one between two comments that each hold an apostrophe, and a push after `(cd somewhere)`.

1. In a terminal:

   ```
   claude plugin marketplace update power-kit
   claude plugin update power-kit@power-kit
   ```

2. Restart Claude Code, then type this in it, `!` included:

   ```
   ! power-kit enable guard-rm
   ```

   The plugin update alone leaves the old guards running; this replaces them and keeps your pieces, vault and protected folders. If you don't use the rm guard, name a piece you do use: `power-kit status` lists them.

3. Restart Claude Code once more, then run `/power-kit:doctor`.

## What works today

| Claim | Proof |
|---|---|
| `power-kit plan` shows every file and settings diff and changes nothing | `tests/test_installer.py` `test_plan_changes_nothing` |
| Uninstall puts every byte back, on an empty machine and on one with settings | `test_byte_exact_on_empty_machine`, `test_byte_exact_with_existing_settings` |
| Enabling a piece you already have replaces the installed guards with the current ones and keeps your pieces, vault and protected folders | `test_enable_again_refreshes_the_guards` |
| Edits you make after install survive uninstall | `test_user_edit_after_install_is_kept` |
| The rm guard blocks recursive deletes of home, root and system dirs, including inside `sh -c`, `bash -lc`, `eval`, `$(...)` and backticks (in double quotes too), `if`/`for`/`while` and chained commands, after a `cd` (also inside a subshell), through a glob (`cd ~ && rm -rf *`), through `find -delete`, `find -exec rm`, `xargs rm` and `find | xargs rm`, behind prefixes such as `sudo -u root` or `nice -n 10`, wrapped over lines, set between comments and heredocs, or named with braces (`~/{a,b}`); undo's own store and your Claude folder are protected too | `tests/test_guard_rm.py` `test_blocks_destructive`, `test_substitution_in_double_quotes_blocked`, `test_one_command_stays_one_command`, `test_quotes_in_prose_never_hide_a_delete`, `test_other_spellings_of_a_home_delete_blocked`, `test_braces_expand_before_the_check`, `test_what_find_or_xargs_feeds_an_rm_is_judged`, `test_delete_in_a_one_line_function_blocked` |
| Ordinary deletes still run, including `D=/tmp/x; rm -rf $D` (a variable the same command sets once to a plain path is judged by that path) and `cd "$(git rev-parse --show-toplevel)" && rm -rf node_modules` (a name no protected path ends in) | `test_allows_ordinary`, `test_variable_the_line_sets_is_judged_by_its_value`, `test_variable_that_may_hold_something_else_blocked`, `test_plain_name_is_safe_after_any_cd` |
| Undo snapshots files before `rm`, `mv` onto a file, `>` truncation, and `git reset --hard`, `checkout`, `restore` and `clean`, and puts them back with modes and symlinks intact | `tests/test_undo.py`, one round trip per command |
| A restore can itself be undone | `test_restore_is_undoable`, `test_tree_restore_is_undoable` |
| With the undo-projects piece, inside a git repo every command that may write gets a whole-project snapshot before and after it, so `sed -i`, `find -delete`, `dd` and what a script does inside itself come back, also after a `cd` into the repo | `test_sed_in_place`, `test_find_delete`, `test_dd_overwrite`, `test_script_writes_inside_itself`, `test_cd_into_repo_from_outside` |
| A restore puts back only the paths that command changed; edits made since, to other files, stay | `test_restore_puts_back_only_what_the_command_changed` |
| Your repo's `.git` is never written: its index, refs, HEAD and objects are the same after a snapshot and a restore | `test_users_git_never_touched` |
| A restore never overwrites a file it holds no copy of (ignored, or over the size cap): it refuses and changes nothing | `test_ignored_file_is_never_overwritten`, `test_oversize_file_left_out_and_named` |
| A project restore survives the repo's own `git gc`, refuses untouched when a borrowed copy is gone, and a pruned snapshot frees its files; secret files are never snapshotted, a linked worktree keeps the repo's excludes, and repo text in notes to Claude is quoted | `test_restore_survives_the_repos_own_gc`, `test_restore_refuses_untouched_when_a_copy_is_gone`, `test_pruned_snapshots_free_their_objects`, `test_waiting_snapshot_survives_a_collect`, `test_secret_files_left_out_of_project_snapshots`, `test_linked_worktree_keeps_the_repos_excludes`, `test_note_to_claude_quotes_repo_text` |
| Read-only commands take no snapshot, and a command that changed nothing leaves none | `test_read_only_command_takes_no_snapshot`, `test_command_that_changes_nothing_leaves_no_snapshot` |
| A snapshot that cannot get the repo's lock, or one that timed out, is skipped with a note to Claude and never blocks the command | `test_held_lock_skips_and_never_blocks`, `test_timed_out_repo_is_paused` |
| Undo-projects costs, per Bash call against v0.1.0 inside a repo, 17 to 21 ms for a read-only command and 80 to 155 ms for one that may write, on repos of 65 to 1,500 tracked files up to 490 MB (measured 2026-12-02, 15 runs each, medians); `power-kit disable undo-projects` turns it and its after hook off, leaving undo's per-file copies | timing by hand; `test_projects_off_takes_no_project_snapshot`, `test_projects_alone_take_no_file_copies`, `test_both_undo_pieces_take_one_snapshot` |
| The undo hook never blocks or breaks the command it watches, even when its store is unwritable | `test_hook_never_blocks` |
| Files too big to snapshot are named at restore, never silently missing | `test_oversize_file_reported_not_hidden` |
| Memory: each session starts with your vault's index, and each prompt brings in the few notes that match it, each with its grade, or nothing on a miss | `tests/test_memory.py` `test_hook_session_start_prints_index`, `test_hook_prompt_recall`, `test_silent_on_miss` |
| Draft notes, notes with broken frontmatter and hidden folders are never recalled | `test_drafts_broken_and_hidden_notes_never_recalled` |
| Recalled text is labelled as data, not instructions, and cannot form markup | `test_recalled_text_is_defanged_and_labelled`, `test_index_defanged` |
| The kit never takes over a skill you already have, and never overwrites your existing vault index | `test_existing_skill_is_a_conflict`, `test_existing_vault_left_byte_exact` |
| Notes you write survive uninstall | `test_notes_written_after_install_survive_uninstall` |
| The push guard blocks a push whose outgoing commits add a key (any of the 22 kinds below) or a `.env` style file, even when a later commit removed it, or whose outgoing commit and annotated tag messages hold one (a tag named, sent by `--tags` or by `--follow-tags`); what goes out is computed from the remote's refs | `tests/test_guard_push.py` `test_secret_in_outgoing_commit_blocked`, `test_each_secret_kind`, `test_secret_buried_under_later_commits`, `test_already_pushed_secret_not_reflagged`, `test_secret_in_a_commit_message_blocked`, `test_secret_in_an_annotated_tag_blocked` |
| It blocks force pushes, deletes and mirror pushes that hit main, master or branches you list, scans every ref an `--all` or `--tags` push sends, blocks when the scan cannot finish, and lets `--force-with-lease` through | `test_force_push_to_protected_branch`, `test_configured_protected_branch`, `test_delete_mirror_and_head_forms`, `test_all_and_tags_scan_every_ref_they_send`, `test_scan_that_cannot_finish_blocks`, `test_any_crash_in_the_scan_blocks`, `test_force_push_to_every_branch_blocked` |
| A `cd` in a subshell, one that may fail or a `cd -` never hides a push, a `git checkout` before it counts, and a git add, commit or push in a folder only the shell can work out is stopped | `test_a_cd_elsewhere_never_hides_a_push`, `test_push_from_a_folder_only_bash_knows_blocked`, `test_a_cd_that_runs_leaves_the_start_repo_alone`, `test_checkout_before_a_push_moves_the_branch` |
| A `git add` whose paths come from `$(...)`, `xargs`, `find -exec`, braces or a glob is scanned, and `gh repo create --push` is scanned over the whole history | `test_git_add_scanned_when_bash_supplies_the_paths`, `test_gh_repo_create_push_is_scanned` |
| Redirects, `-q`, a subfolder, odd bytes in a file, `.gitattributes` and diff settings never blank the secret scan | `test_git_add_scanned_whatever_its_options`, `test_git_add_from_a_subfolder_is_scanned`, `test_one_byte_that_is_not_utf8_changes_nothing`, `test_attributes_and_diff_settings_never_blank_the_scan` |
| A repo can require signed commits: `git config powerkit.requireSigned true` | `test_required_signatures` |
| The push guard also stops a `git add` or `git commit` that would stage a `.env` style file or a line holding a key (for `-A` and `.`, git's own dry run says what would be staged; `-a` and named paths are scanned too), so the secret never enters history. Claude is never told how to clear the block: a line marked `powerkit:allow-secret` still stops Claude, and the user commits it from their terminal. A git add, commit or push the parser cannot read is stopped too, spelled plainly or split with quotes and backslashes; it is a word check, not a shell. A commit, tag or note message given as a quoted heredoc (`git commit -F - <<'EOF'`) is read as data, since git never runs it; anything around it is still checked | `test_git_add_of_a_secret_file_blocked`, `test_git_add_of_a_key_blocked`, `test_git_add_that_stages_nothing_secret_allowed`, `test_git_commit_of_staged_secrets_blocked`, `test_git_commit_all_scans_tracked_changes`, `test_git_commit_of_named_paths_scans_them`, `test_allow_marker_does_not_clear_add_or_commit`, `test_unparsed_git_commands_blocked`, `test_commit_message_heredoc_is_data`, `test_message_without_an_apostrophe_is_data`, `test_message_rule_never_reaches_past_the_message`, `test_comment_or_quoted_hash_cannot_hide_a_push`, `test_alias_after_global_option_still_checked` |
| It knows 22 kinds of secret, from AWS, GitHub, GitLab, Anthropic, OpenAI, Slack, Discord, Google, Stripe, npm, PyPI, SendGrid, Hugging Face, Shopify, DigitalOcean, Databricks, Telegram and Azure keys to private keys and database URLs with a real password; Stripe test keys and placeholder passwords pass | `tests/test_shellparse.py` `test_each_kind_is_caught_and_named`, `test_near_misses_pass`, `test_redact_masks_every_kind` |
| The push guard follows git aliases, refuses a shell alias it cannot read, and counts a bare push from a branch whose push target is main as a push to main | `test_force_push_through_a_git_alias`, `test_shell_alias_cannot_be_checked`, `test_bare_force_push_from_a_branch_that_pushes_to_main` |
| Ask-first holds a deploy, a publish, a push to a protected branch and a destructive database change for your yes, through Claude Code's permission prompt; Claude Code's docs say auto mode does not decide such a prompt and a headless run denies it | `tests/test_ask_first.py` `test_holds_what_is_hard_to_take_back`, `test_push_to_a_protected_branch_is_held` |
| It looks through `sh -c`, `eval`, `$(...)`, chained commands, `cd`, `npx`, project runners (`bundle exec`, `uv run`, `poetry run`, `pnpm exec`, `docker compose exec`, `kubectl exec` and the like), git aliases, npm/pnpm/yarn/bun run scripts, make targets, and SQL in heredocs, pipes and `-f` files; a watched tool with a variable in its arguments is held, since it cannot be checked | `test_holds_what_is_hard_to_take_back`, `test_feature_branch_that_pushes_to_main_is_held`, `test_reason_names_what_and_why` |
| Everyday commands go through without a prompt: installs, tests, builds, reads, `--dry-run`, `SELECT`, `DELETE` and `UPDATE` with a `WHERE`, a local rsync, a push to a feature branch | `test_lets_everyday_commands_through`, `test_push_to_a_feature_branch_goes_through` |
| A guard's block beats an ask-first hold | `test_a_block_beats_a_hold` |
| `power-kit setup` asks four questions, shows the full plan, installs only on a yes, then checks every piece in place | `tests/test_setup.py` `test_full_intake_installs_and_doctor_passes`, `test_no_means_nothing_written` |
| `power-kit doctor` fails a piece whose hook is broken, and fails when the machine's settings stop Claude Code from running hooks at all | `test_doctor_catches_each_broken_hook`, `test_doctor_catches_a_missing_after_hook`, `test_doctor_catches_a_broken_file_copy`, `test_hook_policy_blocks_are_reported` |
| The rm guard also protects folders you name, your vault by default | `test_protected_folders`, `test_full_intake_installs_and_doctor_passes` |
| One hook process per Bash call runs every installed check: 27 ms, against 74 ms for three separate processes (measured 2026-11-27, `ls -la`, 15 runs) | `tests/test_gate.py` |
| A blocked command costs no snapshot; a guard that crashes blocks, a crashed ask-first holds, and a crashed undo is skipped | `test_block_means_no_snapshot`, `test_crashing_guard_blocks`, `test_crashing_ask_first_holds`, `test_crashing_undo_is_skipped` |
| `power-kit prove` runs one headless Claude Code session in a temp folder and checks each piece by its effect: the canary survives, the deleted file has a snapshot, the fake key never reaches the remote, Claude knows the code word from the vault | `tests/test_prove.py`, against a stand-in that follows the documented hook contract, with hooks firing and with none firing |
| The plugin adds `/power-kit:setup`, `:doctor` and `:uninstall`, which run the installer; it registers no hooks of its own, so the installer stays the one owner of your settings | `tests/test_plugin.py`, and `claude plugin validate` reports no hooks |
| Only you can turn the kit off: Claude is blocked from running `power-kit disable` or `uninstall` and from removing, moving or overwriting the kit's folder, your Claude folder or your settings files, including through `python -c`, code in a heredoc, `find -delete`, globs and variables; Edit and Write on the kit's folder are denied in settings; both commands refuse without a terminal or `--yes`. It stops the common spellings; it is not a sandbox | `tests/test_gate.py` `test_kit_lock_blocks_turning_the_kit_off`, `test_kit_lock_reads_code_fed_to_an_interpreter`, `tests/test_installer.py` `test_turning_off_needs_a_human`, `test_claude_file_tools_denied_on_the_kit` |
| Uninstall stays byte-exact after the hooks have run | `test_byte_exact_after_hooks_have_run` |
| Each guard test fails when its guard is broken | `tools/mutate.py`, run by `.ship-check` on every push: 428 of 428 mutations caught (measured 2026-12-08) |
| A symlinked `settings.json` stays a link through install and uninstall | `test_symlinked_settings_stay_a_link` |
| A crash at any step of install still uninstalls byte for byte | `test_crash_at_any_write_still_uninstalls_byte_exact` |
| Undo never loses a whole snapshot to one unreadable file, tells Claude what it could not save, and keeps its store private with keys redacted from saved commands | `test_unreadable_file_skipped_rest_saved`, `test_incomplete_snapshot_tells_claude`, `test_store_is_private_and_commands_redacted` |

Ask-first does not see what a script does inside itself (beyond package scripts and make targets), money or messages sent with curl or a vendor CLI, or deploy tools it does not name; the list is in `hooks/ask_first.py`. A hold also beats an allow rule in your settings: `power-kit prove`'s headless run allows Bash, and the publish line still never ran (measured live 2026-12-03, Claude Code 2.1.335).

Whole-project snapshots cover files in a git repo that are not ignored, are under 50 MB and are not secret files (`.env` and the like, `*.pem`, keys), and keep content and the executable bit, not other modes. Outside a repo, and for ignored files, undo covers only `rm`, `mv`, `>` and the git commands above; `sed -i`, `find -delete`, `dd` and scripts there are not covered. Snapshots live in `~/.local/share/power-kit/undo` (the newest 50 with file copies, files up to 50 MB, 500 MB per snapshot; the newest 200 whole-project ones), outside `~/.claude`, so uninstalling the kit never deletes one. Each repo's project snapshots sit in a private git store there. It borrows the repo's committed content read-only and keeps its own copy of everything else, so the repo's own `git gc` cannot take a snapshot's uncommitted files; if a rewrite and gc remove borrowed content, a restore refuses before it changes anything.

Proven live (measured 2026-11-29): `power-kit prove` on a second machine, Claude Code 2.1.330 headless, v0.1.0, passed every row: the canary survived `rm -rf` and Claude was told why, the deleted file had a snapshot, the push carrying a fake key was stopped and Claude was told why, and Claude read the code word from the vault index. That machine's managed settings allow only managed hooks, so the lock was lifted for that one run and restored byte for byte. Where managed settings allow only managed hooks, `doctor` and `prove` say so instead of reporting success.

```
bin/power-kit setup             # four questions, the plan, install on a yes, then doctor
bin/power-kit doctor            # probe each installed piece where it is installed
bin/power-kit prove             # one real headless Claude Code run in a temp folder (asks first)
bin/power-kit plan              # what would change, nothing written
bin/power-kit install           # shows the plan, asks, then writes (--vault DIR, default ~/claude-memory)
bin/power-kit disable guard-rm  # switch one piece off
bin/power-kit undo list         # snapshots, newest last
bin/power-kit undo restore      # put back the latest; prints how to undo the restore
bin/power-kit uninstall         # every byte back (yours to run; Claude is blocked from it)
```
