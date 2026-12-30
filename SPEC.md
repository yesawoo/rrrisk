# The Rrrisk format

Version 0.1, draft. It may still change.

A `.rrrisk` file is a risk profile: it says how much is at stake in the folder it sits in. A rating is the highest level that
applies to a change. The words **must** and **must not** are requirements for a file or for a tool that rates changes.

## The file

```
# Comments start with a hash.
risk: medium
why: Public storefront. A mistake shows, and is quick to fix.
here: high
downtime_cost_per_hour: 250 EUR
reviewed: 2026-12-30
```

| Key | Required | Value |
|---|---|---|
| `risk` | yes | The level of this folder and everything under it: `low`, `medium`, `high` or `critical` |
| `why` | yes | One line, at most 200 characters: what is at stake |
| `here` | no | A level higher than `risk`, for files directly in this folder and not in its subfolders |
| `downtime_cost_per_hour` | no | What an hour of this being down costs: an amount, a space and a currency code |
| `reviewed` | no | The day a person last looked at this profile and agreed with it, as `YYYY-MM-DD` |

### Levels

These are guidance. The people who own the folder decide.

| Level | Rank | Use it when a mistake |
|---|---|---|
| `low` | 1 | is cosmetic, or touches nothing that is live |
| `medium` | 2 | breaks something live that is small, internal or quick to put right |
| `high` | 3 | exposes personal data, speaks publicly in your name, or breaks something others depend on |
| `critical` | 4 | loses money or data for good, leaks credentials, or can take down or change everything else |

### Syntax

- The file must be a regular file, not a link, named exactly `.rrrisk`.
- It must be UTF-8 without a byte order mark, at most 2048 bytes, with LF line endings.
- Each line is blank, a comment, or `key: value`. A comment or key starts in the first column. One space follows the colon, and
  nothing follows the value. A comment cannot share a line with a key.
- A key must not appear twice, and there are no other keys.
- Control characters and invisible formatting characters are not allowed anywhere, comments included.
- An amount is 0 or more, with no sign, no separators, no leading zeros and at most twelve digits before and three after the
  decimal point. A currency code is three capital letters, as in ISO 4217. A tool need not check that the currency exists.
- A review date is a real calendar date.
- A file that breaks any of these rules is **invalid** as a whole.

Nothing in the file is executed.

## Rating a change

1. **Paths.** Take every path the change adds, edits or deletes. A renamed file counts as both its old and its new path.
2. **Climb.** For each path, collect the profiles in its folder and every folder above it, up to the repository root. The path
   gets the highest level among them. A folder can raise the level above it and never lower it.
3. **Both sides.** Do this with the profiles of the base branch and again with those of the change, and keep the higher result.
   A change cannot lower its own rating.
4. **The change** gets the highest level of any of its paths.

| Case | Result |
|---|---|
| No profile covers a path | `high` for that path |
| A profile is invalid | `critical` for everything it covers |
| The change lowers or removes a profile | at least `high`, and the profile is reported |
| There are no changed paths, or a commit cannot be read | no rating, which must not be read as low |

**The root is the floor.** A profile in the root applies to the whole repository, so a high root makes every rating high. Keep it
`low`, and use `here` for the files in the root itself. A new folder with no profile of its own then inherits `low`, so check
that the folders you care about have one.

**Downtime cost.** A rating reports the highest amount for each currency among the profiles that apply. Amounts are not added up,
because nested folders can describe the same outage, and not converted. The cost never changes the level. No amount means nobody
has given one, not that downtime is free.

## Reviews

- A profile must be reviewed at least every 6 months. A review means a person has read the level, the reason and any cost,
  compared them with what the folder does now, and kept or changed them. They then set `reviewed` to that day.
- Editing a profile is not a review. A tool must not set or change the date unless a person has confirmed the review.
- A review counts up to and including the same day 6 months later, or the last day of that month if it is shorter: 31 August
  counts until 28 February, or 29 February in a leap year. After that it is **overdue**. No date also counts as overdue.
- A date more than one day in the future is an error.
- A tool should warn from 30 days before a review runs out, and should be able to report overdue reviews without failing, so an
  old profile does not block unrelated work.
- **A rating must not depend on the review date or on today's date.** An overdue profile keeps its level.

The date is written in the file, not taken from version control: a commit shows that a file changed, not that anyone reviewed it,
and dates from history are lost when commits are squashed, clones are shallow or folders are copied.

## What a rating is not

It is one signal about where a change lands. It does not judge the change. A low rating is no reason to skip a review or a test.

## Untrusted input

Paths and `why` lines come from whoever wrote the change. A tool that prints them must treat them as text: they can contain
Markdown, or instructions aimed at an AI. Run the rating tool from the base branch, not from the change it rates. Printed in a CI log, they could also pass for a
command to the CI system, such as `::error::` or `##[error]` in GitHub Actions.
