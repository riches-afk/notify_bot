# Commit Message Guidance

Use this guidance when drafting a commit message. Repository-specific
requirements and explicit user instructions take precedence over these
defaults.

## Style And Length

- Write concise English imperative subjects.
- Use `<type>: <summary>` by default. Use
  `<type>(<scope>): <summary>` when that format is used by the repository.
- Preserve exact identifier capitalization. Don't end the subject with a
  period.
- Aim for 64 characters or fewer. The maximum is 72 characters for the full
  subject, including type and optional scope.
- A subject-only message is the default. A body is optional, with no minimum
  word count or arbitrary line limit.
- If a body helps, separate it from the subject by one blank line and wrap
  prose at 72 characters. Unbreakable identifiers may remain intact.
- Explain what changed and why when known. Don't invent motivation or pad
  the message to meet a length target.

## Types

Choose a type that reflects the primary purpose of the change:

- `feat`: add functionality.
- `fix`: correct a defect.
- `refactor`: restructure code without changing behavior.
- `perf`: improve performance.
- `docs`: change documentation.
- `test`: add or change tests without an implementation change.
- `build`: change build or packaging configuration.
- `ci`: change continuous integration configuration.
- `deps`: add, update, or remove dependencies.
- `chore`: make other routine maintenance changes.
- `revert`: undo an earlier change.

For implementation changes with their direct regression tests, prefer the
implementation type over `test`. Keep those tests with the behavior they
cover. Use scopes only when the repository uses them and a scope clarifies
the affected area.

## Read-Only Drafting Workflow

1. Read the request and any applicable repository guidance.
2. Inspect the current status, the full staged diff, and relevant file
   context. An explicit user-provided scope takes precedence. Otherwise,
   use staged changes when present, and don't silently include unstaged or
   untracked changes.
3. If nothing is staged, use the explicitly requested scope. Clarify only
   when ambiguity prevents an accurate draft.
4. Read the full diffs and relevant content for the selected scope, not just
   filenames or statistics. Read untracked content only when it is in scope.
5. Consider separate messages for independently revertible changes. Keep a
   behavior change with its direct regression tests.
6. Draft from the verified scope and context. Check every claim against what
   was actually inspected or observed, then apply the self-check below.

## Evidence And Authorization

Don't run tests solely to compose a message. Report automated checks only
when they were actually run and their outcome was observed. Distinguish
those results from any manual or environment-specific validation required
for the change. Don't claim unrun validation passed or add hypothetical
validation requirements.

Drafting a message alone doesn't authorize staging, committing, amending,
rewriting history, merging, pushing, publishing, changing Git configuration,
or editing unrelated files. Follow authorization already supplied by the
user; don't treat this guidance as permission for actions not authorized.

Include attribution trailers and issue references only when repository
conventions require them or when they are requested and supplied as
applicable. Never invent authorship or references.

For an expressly requested merge message, follow repository merge-message
conventions and use verified branch names. Don't impose a format that the
repository doesn't require.

When asked only for a message, return only the proposed message, without
command wrappers or commentary. For multiple requested candidates, label
them clearly outside the message text.

## Format Examples

These examples illustrate format only. They don't claim current changes or
test runs. The optional body gives rationale, not validation evidence.

Subject-only default:

```text
fix: handle empty configuration files
```

Optional scoped subject:

```text
test(parser): cover quoted values
```

Subject with an optional rationale body:

```text
docs: explain configuration precedence

Readers need to know which setting takes effect when values conflict.
```

## Final Self-Check

- Does the message match only the verified, requested scope?
- Is the English subject imperative, concise, period-free, and faithful to
  identifier capitalization?
- Does the subject use the repository's format, with a supported type and
  optional scope only when that format is used?
- Is the full subject at most 72 characters, aiming for 64?
- If there's a body, is it separated by one blank line and wrapped at 72
  characters except for unbreakable identifiers?
- Are motivations and evidence truthful, with unrun required validation
  clearly distinguished?
- Are attribution trailers and references included only when required or
  requested and supplied, with none invented?
- Have the user's scope and the read-only drafting boundary been respected?
