"""V2 track C: plain words for the app's own vocabulary.

The pages a new user meets say things in everyday English; the precise term
stays one hover away (the `term` macro in templates/_term.html renders an <abbr>
whose tooltip names it) and
all of them are listed on `/help/words`. Config keys, YAML fields and
database values keep their names: this is wording on web pages only.
"""

from __future__ import annotations

# key -> (plain words, precise term, one-line explanation)
TERMS: dict[str, tuple[str, str, str]] = {
    'sentinel': (
        'price watcher', 'sentinel',
        (
         "The part of the app that checks every active strategy's rules against "
         'current prices, on a timer, while the market is open.'
        )),
    'strategy': (
        'strategy', 'strategy',
        (
         'A written plan for one stock: why you hold it (the thesis), how big the '
         'position should be, and rules for what to do when the price moves.'
        )),
    'rule': (
        'rule', 'rule',
        (
         'One line of a strategy: a condition on the price or your position, and '
         'what to do when it becomes true.'
        )),
    'hard': (
        'acts directly', 'hard rule',
        (
         "When this rule's condition becomes true, its action goes straight to the "
         'approval step of the strategy. No AI model is asked for an opinion.'
        )),
    'soft': (
        'agent reviews first', 'soft rule',
        (
         "When this rule's condition becomes true, the agent first looks at news "
         'and context and gives its view, then the action goes to the approval '
         'step.'
        )),
    'authorization': (
        'who decides', 'authorization',
        (
         "A strategy's setting for how far the app may go on its own: alerts only "
         '(notify), ask you before every order (confirm), or place orders without '
         'asking (auto).'
        )),
    'notify': (
        'alerts only', 'authorization: notify',
        (
         'The app tells you when a rule becomes true and does nothing else.'
        )),
    'confirm': (
        'ask me each time', 'authorization: confirm',
        (
         'Every order waits for your Approve or Reject.'
        )),
    'auto': (
        'runs by itself', 'authorization: auto',
        (
         'Orders from this strategy are placed without asking you. They still pass '
         'the fixed safety limits.'
        )),
    'draft': (
        'draft, active, paused, archived', 'strategy status',
        (
         'Draft: saved, not switched on. Active: the price watcher checks its rules '
         'while the market is open. Paused: switched off for now. Archived: kept '
         'for reference.'
        )),
    'armed': (
        'armed', 'armed / triggered',
        (
         'A rule is armed while it waits for its condition. After it fires it is '
         'triggered and stays quiet until it is re-armed.'
        )),
    'pending': (
        'action needed', 'pending review',
        (
         'An order or a strategy change the agent proposed, waiting for you. '
         'Nothing happens until you approve or reject it. They are listed under '
         '"Action needed" on the Desk, and on the full Action needed page.'
        )),
    'numbers': (
        'order card 4, paused order 2, plan edit 1', 'review id, cooling-off id, plan edit id',
        (
         'Order cards, orders paused for a second look and plan edits are numbered '
         'separately, so one number can mean different things. The pages and the '
         'chat say which one they mean. To confirm a paused order or a plan edit in '
         'chat, reply "confirm" and its number, for example "confirm 2".'
        )),
    'condition': (
        'when (exact rule)', 'condition',
        (
         'The test a rule checks, such as "price < 215 and position_weight < 0.12". '
         'Cards say it in plain words ("the price is below $215 and your position is '
         'under 12% of the portfolio"); "exact rule" shows it as written.'
        )),
    'plan': (
        'your plan', 'plan profile',
        (
         'What you told the agent about your investing: how long, what for, the '
         'largest share one stock may take, the cash to keep, the loss you can '
         'stand and your own rules. Only you can change it.'
        )),
    'plan check': (
        'plan check', 'plan check (fits / stretches / breaks)',
        (
         'A line on an order or strategy change saying how it compares with your '
         'plan: fits, stretches (close to one of your limits) or breaks (goes past '
         'one).'
        )),
    'cooling-off': (
        'paused for a second look', 'cooling-off',
        (
         'An order proposed in chat that goes against your own plan is paused, '
         'not turned into an order card. You confirm it ("I still want it") or drop '
         'it.'
        )),
    'regime': (
        'approval mode', 'regime',
        (
         "A setting for the Alpaca paper account that says whether the agent's "
         'nightly strategy changes need your approval (human) or apply on their '
         'own (auto). Practice accounts start with everything needing approval.'
        )),
    'reflection': (
        'nightly review', 'reflection',
        (
         'After the market closes the agent looks back at the day, writes a short '
         'report and may propose changes to your strategies.'
        )),
    'practice': (
        'practice account', 'practice mode',
        (
         'A simulated account built into this app. The cash is virtual, orders are '
         'filled by the app at the latest quote, and nothing reaches a broker.'
        )),
    'paper': (
        'paper account', 'paper trading',
        (
         'A simulated account run by the broker Alpaca with imaginary money. It '
         'behaves like a real account but nothing real is bought or sold.'
        )),
    'shadow': (
        'shadow account', 'shadow ledger',
        (
         'A notebook of what you hold at your real broker. You tell the agent what '
         'you own and what you traded; it advises, and you place every order '
         'yourself. The app never connects to that broker.'
        )),
    'risk gate': (
        'safety limits', 'risk gate',
        (
         'Fixed limits every order must pass, whoever proposed it: a largest order '
         'size, a largest share of the account in one stock, a daily trade count.'
        )),
    'thesis': (
        'thesis', 'thesis',
        (
         'In a sentence or two, why you want to own this stock.'
        )),
    'equity': (
        'equity', 'equity',
        (
         'What the whole account is worth right now: cash plus the current value '
         'of everything it holds.'
        )),
    'buying power': (
        'buying power', 'buying power',
        (
         'How much the account can spend on new purchases at the moment. In these '
         'simulated accounts it is usually the cash.'
        )),
    'fill': (
        'filled', 'fill',
        (
         'An order is filled when the purchase or sale actually happens, at a '
         'price. "Fills at next open" means it waits for the market to open.'
        )),
    'stop-loss': (
        'stop', 'stop-loss',
        (
         'A rule that sells when the price falls below a level you chose, to '
         'limit how much a position can lose.'
        )),
    'yaml': (
        'strategy file', 'YAML',
        (
         'Each strategy is saved as a small text file in a format called YAML. The '
         '"exact change" view shows that file before and after, line by line.'
        )),
    'tokens': (
        'tokens', 'tokens',
        (
         'The small pieces of text (about three quarters of a word each) an AI '
         'model reads and writes. Providers charge by the token, and a model can '
         'keep only so many in view at once.'
        )),
    'api key': (
        'key', 'API key',
        (
         'A long secret code from an AI provider that lets this app use your '
         'account there. Using a model this way is billed separately from a '
         'chat subscription such as ChatGPT or Claude.'
        )),
    'tool calling': (
        'can use tools', 'tool calling (function calling)',
        (
         'Whether a model can ask the app to do things for it, such as look up a '
         'price or write a strategy draft. The advisor needs this; many local '
         'models list it as "tools".'
        )),
    'benchmark': (
        'compare with', 'benchmark',
        (
         "Another line drawn next to your account's on the dashboard chart, such "
         'as the S&P 500 (SPY) or the Nasdaq 100 (QQQ), so you can see how your '
         'account did against it. It is a reference, not advice.'
        )),
    'index fund': (
        'index fund', 'ETF tracking an index',
        (
         'A fund that holds the stocks of a market index. SPY follows the S&P 500 '
         '(500 large US companies); QQQ follows the Nasdaq 100 (100 large '
         'companies on the Nasdaq exchange).'
        )),
    'pts': (
        'pts', 'percentage points',
        (
         'The gap between two percent changes. If you are up 5% and the S&P 500 '
         'is up 8%, you are 3 pts behind it (not 3%).'
        )),
    'dividends included': (
        'dividends included', 'total return (adjusted closes)',
        (
         "A comparison line that counts the fund's dividends as if they were "
         'reinvested, so it shows what holding the fund would have earned, not '
         'just its price.'
        )),
    'llm': (
        'AI model', 'LLM',
        (
         'The language model the agent thinks with. You connect one with a key '
         'from a provider, or run one on your own computer.'
        )),
}


# `pending_reviews.source` on a card's chip, in the words the Desk uses.
SOURCE_WORDS: dict[str, str] = {"reflection": "nightly review", "sentinel": "rule fired",
                                "chat": "proposed by the agent in chat"}


def tip(key: str) -> str:
    """The tooltip text alone, for a `title` attribute."""
    plain, precise, meaning = TERMS[key]
    return meaning if precise == plain else f"Precise term: {precise}. {meaning}"


def glossary_rows() -> list[dict]:
    rows = [{"key": k, "plain": plain, "precise": precise, "meaning": meaning}
            for k, (plain, precise, meaning) in TERMS.items()]
    return sorted(rows, key=lambda r: r["plain"].lower())
