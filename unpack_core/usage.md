# The format for usage, limits and harness names

Harnesses count different things: one counts credits, another tokens. [`usage.py`](usage.py) defines one format for all of them, so that no other part has
to know which harness it is looking at. The server and the website don't use it yet.

## Usage: what something took

A list of amounts, one for each unit.

| Field | What it is |
| --- | --- |
| `unit` | `credits`, `tokens`, or another id that a harness declares |
| `amount` | The figure, or `null` if it is unknown |
| `basis` | `exact`, `estimate`, `at_most` or `unknown` |
| `input`, `output`, `cached` | Only for tokens: new input, output, and input served from the cache |

- The `amount` of tokens is `input`, `output` and `cached` together. Tokens written to the cache are new, so they are part of `input`.
- Unknown is not zero. A sum with an unknown figure is unknown. A harness that can't tell what something took lists its unit with `null`.
- A sum of an exact and an estimated figure is an estimate. A sum of an exact figure and an upper limit is an upper limit.
- Amounts of different units can't be added: `Amount + Amount` raises `MixedUnits`. `Usage + Usage` adds each unit on its own and keeps them side by side.

Figures stored before this format existed are read with `usage_of_cost` (a finding) and `usage_of_credits` (a session or a turn). Of the old bases,
`upper_limit` is `at_most`, and `after_first_failure` is `exact`: it was measured from the log, and says which part of the session was counted.

## AccountAllowance: how much of a plan is used

Only for harnesses that say so.

| Field | What it is |
| --- | --- |
| `window` | Such as `5 hours` or `week` |
| `percent_used` | Of the limit, or `null` if unknown |
| `resets_at` | When the window starts over, or `null` if unknown |
| `read_at` | When this was read |

It belongs to the whole account, and the person's other work counts too. So it is not part of `Usage`, and it is never shown as the cost of a session.
Text for people comes from `text()`, which says that.

## HarnessDescription: how a harness is shown

| Field | What it is |
| --- | --- |
| `id`, `name` | The id is the `agent` of its sessions |
| `unit` | The main unit: its `id`, the word for `one` and for `many`, and the `decimals` to write |
| `limits` | `amount_per_day`, `pause_at_percent`, both or none |
| `words` | What it calls a `rule_file` and several `rule_files` |

## Examples

Each block holds all three things for one harness. The figures are made up. A test reads these blocks, so they stay true.

### Kiro

```json
{
  "harness": {
    "id": "kiro",
    "name": "Kiro",
    "unit": {"id": "credits", "one": "credit", "many": "credits", "decimals": 2},
    "limits": ["amount_per_day"],
    "words": {"rule_file": "steering file", "rule_files": "steering files"}
  },
  "usage": {"amounts": [{"unit": "credits", "amount": 1.25, "basis": "exact"}]},
  "allowances": []
}
```

### Claude Code

Support for it is in progress. This is the format its figures will have. With an API key there is no plan, so `allowances` is empty.

```json
{
  "harness": {
    "id": "claude-code",
    "name": "Claude Code",
    "unit": {"id": "tokens", "one": "token", "many": "tokens", "decimals": 0},
    "limits": ["amount_per_day", "pause_at_percent"],
    "words": {"rule_file": "CLAUDE.md", "rule_files": "CLAUDE.md files"}
  },
  "usage": {"amounts": [{"unit": "tokens", "amount": 48200, "basis": "exact", "input": 6000, "output": 2200, "cached": 40000}]},
  "allowances": [
    {"window": "5 hours", "percent_used": 31, "resets_at": "2027-01-04T14:00:00Z", "read_at": "2027-01-04T10:12:00Z"},
    {"window": "week", "percent_used": 63, "resets_at": "2027-01-07T09:00:00Z", "read_at": "2027-01-04T10:12:00Z"}
  ]
}
```

### Parrot

An invented harness with a unit of its own. Its log doesn't always say what something took.

```json
{
  "harness": {
    "id": "parrot",
    "name": "Parrot",
    "unit": {"id": "seeds", "one": "seed", "many": "seeds", "decimals": 0},
    "limits": ["amount_per_day"],
    "words": {"rule_file": "house rule", "rule_files": "house rules"}
  },
  "usage": {"amounts": [{"unit": "seeds", "amount": null, "basis": "unknown"}]},
  "allowances": []
}
```
