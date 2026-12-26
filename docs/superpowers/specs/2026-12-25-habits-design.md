# Habits: spot a pattern, remind at the right moment, show whether it changed

Flag: `HABITS` / `SHADOW_HABITS` (per account, off by default; joins the
advisor features a fresh practice install switches on).

## Goal

The owner spends two or three minutes a day, or ten a week. Over months the
app helps them drop one bad trading habit or build one good one: it finds the
pattern in what they actually did, they choose one to work on, it speaks up
when the moment comes round again, and it shows whether things changed.

## Principles

1. **Code detects, counts and decides when to speak.** The model may word a
   chat reply around a finding; it never creates, counts or dismisses one.
2. **Every claim carries its evidence**: the date, the stock, the number that
   triggered it, and a link to the decision. No evidence, no claim.
3. **The owner chooses the focus.** One at a time. The app may suggest one;
   nothing is a "bad habit of yours" until they pick it.
4. **Opportunities, not only failures.** Each habit has moments where it could
   have gone either way. Each moment is `kept` or `slipped`. Good moments are
   said out loud too: the same detector powers "this is the moment you handle
   well".
5. **Counts, not rates.** "2 of 5 this month, 4 of 6 the month before". No
   percentage, trend word or praise for progress on fewer than 5 moments in
   each of the two periods compared; then say "too few to tell yet".
6. **About behaviour, never returns.** No claim that a habit cost or made
   money, no forecast, no recommendation to buy or sell.
7. **It reminds; it does not block.** The owner's answer stands. A reminder
   for the same moment is given once.
8. **Only the owner's own decisions count.** Orders an `auto` rule placed, and
   anything the agent resolved, are excluded. Holdings syncs and opening
   balances are not trades. A moment whose facts cannot be read is skipped,
   never guessed.

## The first catalogue (fixed in code, versioned)

| Code | Moment | Slipped | Kept |
|---|---|---|---|
| `chase` | the owner buys | price at the buy at least 5% above the previous close | otherwise |
| `average_down` | the owner buys more of a stock trading below their average cost | none of the strategy's own buy rules held at that price, or there is no strategy | one did |
| `no_plan` | the owner buys | no active strategy covered the stock then | one did |
| `skip_stop` | a stop rule fired and asked the owner | they rejected it, or it expired unanswered | they acted on it |
| `quick_rebuy` | the owner buys a stock within 30 days of a stop-out in it | within 5 days | later |
| `sell_early` | the owner sells at a gain a stock whose strategy has a take-profit price | below that price, and no sell rule held | at or above it, or a rule held |

Reuse the thresholds and helpers in `advisor.py`, `impulse_guard.py`,
`compact_cards.py` and `plan_check.py` where they mean the same thing. Use the
strategy version in force at the time (`strategy_versions`), not today's.

## Data

- `habit_events`: account, habit, ref (`trade:12`, `review:40`), ts, ticker,
  outcome, facts (JSON), catalogue version. Unique on account+habit+ref, so
  scans can repeat. The first scan looks back 90 days.
- `habit_focus`: account, habit, direction (`break` | `build`), the owner's own
  sentence (optional, screened like other owner text), started, ended, how it
  ended, and who set it. At most one active per account.

A real fill recorded for a Shadow trade counts at the owner's price and time,
once, however many tables mention it.

## Where the owner meets it

1. **Before a trade.** When the moment is about to happen (a chat order, a
   Shadow pre-trade check, or an order card waiting for them), check the
   proposed trade against the catalogue. For the FOCUS habit: one reminder with
   today's fact and the last occurrence. On a chat order with `IMPULSE_GUARD`
   on, a would-be slip of the focus joins the reasons for a second look. When
   the moment is going well, one short line says so. Other habits stay quiet
   here, apart from what the existing checks already say.
2. **Daily brief.** One line on a day with a moment of the focus habit. Nothing
   otherwise.
3. **Weekly review.** The focus: this week and the last four weeks against the
   four before, by count, with the occurrences. With no focus, at most one
   suggestion, and only from two slips or more in 60 days; one the owner
   declined is not suggested again for 60 days.
4. **Habits page** (`/habits`, linked from Your plan): the focus with its
   moments week by week; the other habits with counts; choose, change or end a
   focus; mark a moment "this one does not count" (kept in the table, excluded
   from counts, reversible).
5. **Chat.** Tools: read habits; propose a focus or ending one. The owner
   confirms through `owner_confirm` or the page. The agent never sets it.

After four weeks with at least five moments and no slip, offer to choose
another. English and Chinese through `i18n`, like the other messages. Page
chrome stays English. JSON under `/api/v1/habits` for a later phone app.

## Boundaries

- Flag off: no code path, prompt, tool list, page or nightly step changes.
  The existing golden tests must stay byte-identical.
- The paper account's study behaviour is untouched.
- No order placed, sized or blocked; no strategy changed; no risk limit read
  differently.
- Tests use invented tickers and prices only.

## Done means

- Unit tests per habit: kept, slipped, boundary value, missing data, excluded
  (`auto`, agent-resolved, sync), strategy version at the time, repeat scan.
- Tests for each surface, both languages, flag off, two accounts apart.
- A seeded demo walk of about 12 weeks: suggestion, choice, reminder, slip,
  kept, progress, offer to choose another.
