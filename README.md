# Jeff-Wight
Repo for info about my private life, such as family, friends, home, home automation, etc.  Useful for AI to store information and help me be more productive.

## Context

- [People](People/README.md): family relationships, birthdays, and context for gift planning.
- [Gifts](Gifts/README.md): gift-planning instructions, preferences, and current directions.
- [Home Automation](Home%20Automation/README.md): network, NAS, smart-home devices, and optimization decisions.

## Cook log

While the grill is on, the integration records the cook to
`<config>/recteq/cooks/<YYYY-MM-DD_HHMM>.csv`: one row every 15 seconds
(configurable) with every numeric reading (setpoint, pit temp, probes, ...).
When the grill turns off it writes a `.json` summary (start, end, duration,
setpoint changes, peaks). Rows are flushed as they're written, and the cook in
progress is remembered across restarts: if Home Assistant restarts mid-cook,
the same cook continues; if the grill was turned off meanwhile, the cook is
closed at its last row. Cooks under 10 minutes are discarded.

Options (Settings > Devices & services > RecTeq > Configure):

- **Record cooks** on/off, and **seconds between rows**.
- **Extra columns**: any entities to record in every row (e.g. probe target helpers).
- **Summary entities**: any entities to record in the summary when the cook
  ends (e.g. meat type and weight helpers).

Events `recteq_cook_started` and `recteq_cook_finished` carry the file paths,
for automations that want to add their own processing.