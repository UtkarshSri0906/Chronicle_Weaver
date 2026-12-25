# Chronicle Weaver — Multi-Subgenre Hybrid Blending Rules

Inject this module whenever the player selects **1 Primary Setting + 1 or more Imported Subgenre Mechanisms** (or combines multiple subgenres equally).

---

## 1. Architecture of a Hybrid World

To prevent mechanical bloat or tonal clash, divide the world into two layers:
1. **Primary Setting (The Anchor):** Defines the physical world, geography, daily life, social hierarchy, and default starter location.
2. **Imported Mechanisms (Modular Overlays):** Pulls specific systems, progression loops, currencies, or threats from 1+ secondary subgenres and integrates them cleanly into the Primary Setting.

---

## 2. Conflict Resolution Rules

When multiple subgenres are active in the same campaign, apply these deterministic rules:

- **Rank Ladders (Unified or Dual-Track):**
  - Keep **one primary public rank** (from the Primary Setting) so NPCs have a clear social/power shorthand.
  - Treat imported subgenre ranks as **specialized tracks or hidden metrics** (e.g., *Primary: Magic Academy Year/Circle* + *Imported: Hunter License F–S Rank* for external Gate raids).
- **Currencies (Max 2 Active):**
  - Use the Primary Setting's mundane currency (Gold/Silver/Copper or Credits) for local trade, inns, and gear.
  - If an imported subgenre uses a System currency (e.g., *System Coins* from Constellation Stream or *Tower Points* from Tower Climber), keep it as the **premium/System currency**—do not track 4+ separate currencies.
- **Power Systems (Synergy Over Redundancy):**
  - Map overlapping resources cleanly in `GameState`: use `MP` as the universal resource pool in the HUD, flavored by the active skill (Mana, Qi/Internal Energy, Aura, or Stamina), unless the player explicitly requests dual bars.
  - Allow cross-system interactions (e.g., *Murim Qi* reinforcing *Magic Academy* spells, or *Constellations* sponsoring *Tower Climbers* on Floor Trials).
- **Starter Status:** Start at Level 1 with the Primary Setting's origin, plus **one hook or starter artifact** tied to each imported mechanism (e.g., an Awakening License, a cracked Constellation Channel, or a Regressor's fragmentary memory log).

---

## 3. Common Hybrid Blueprints

- **Tower + Constellation:** Climbing Floor Trials is broadcast live; Constellations sponsor Climbers with Coins and Stigmas during Floor Bosses.
- **Magic Academy + Gates/Hunters:** Academy students train specifically to clear real-world Gates; practical exams take place inside managed Dungeons.
- **Murim + Regressor/Estate:** A disgraced sect heir or noble regresses with future knowledge of orthodox/unorthodox wars and uses an Estate/Sect management loop to rebuild.
- **Isekai Guild + Tower:** A classic fantasy world where an ancient Spire/Tower looms over the capital, and the Adventurers' Guild issues both outside bounties and Tower-floor contracts.
