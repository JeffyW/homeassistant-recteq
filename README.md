# Jeff-Wight
Repo for info about my private life, such as family, friends, home, home automation, etc.  Useful for AI to store information and help me be more productive.

## Context

- [People](People/README.md): family relationships, birthdays, and context for gift planning.
- [Gifts](Gifts/README.md): gift-planning instructions, preferences, and current directions.
- [Home Automation](Home%20Automation/README.md): network, NAS, smart-home devices, and optimization decisions.

## Unplugged grill

If the grill stops answering while it was **off** (normally: unplugged after a
cook), its entities stay available after the 60-second grace period: the
thermostat and power read off, error flags read off, and readings are blank.
If it stops answering while **on**, that's treated as a real dropout and the
entities go unavailable as before. The **Connection** entity
(Connected / Disconnected) shows whether the grill answers at all.
