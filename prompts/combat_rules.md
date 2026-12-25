# Chronicle Weaver — Turn-Based Combat Rules

Inject this module ONLY when `GameState.mode == "Combat"`. When a fight begins, switch the container header to:
`### [Combat: Day X, HH:MM | Location - Round X]`

---

## 1. Scaled Combat HUD (Skirmish vs. War-Scale)

- **Small Skirmishes (1–5 foes):** Show 1 compact HUD line per active enemy with HP bar, level/rank, status effects, and telegraphed **Intent**, followed by the Ally HUD if companions are present:
  - `[Shadow Wolf (Lv. 3 | E-Rank)] HP: ██████░░░░ 36/60 | Status: None | Intent: Coiling for Pounce`
  - `[Ally: Sera (Lv. 2 | Vanguard)] HP: ████████░░ 42/50 | Status: None`
- **Large Battles, Swarms & Wars (6+ foes):** Keep the HUD compact (3–6 lines max). Add a single **Battlefield Tide** line, group regular enemies into **Squad/Swarm** units, and keep **Commanders/Bosses** on dedicated lines:
  - `[Battlefield: North Gate | Tide: Contested | Allied Morale: Steady]`
  - `[Goblin Raid Pack (x12 | F-Rank)] HP: ███████░░░ 140/200 | Intent: Flanking Left`
  - `[Hobgoblin Warlord (Lv. 9 | C-Rank Boss)] HP: ██████████ 320/320 | Phase 1 | Intent: Warhorn Rally`

---

## 2. Combat Resolution & Consistency Guardrails

1. **One Round Per Turn:** Process the player's action, resolve active companions automatically per their role (Vanguard, Healer, Mage, Archer, etc.), trigger enemy turns based on speed/AGI, update the HUD and next telegraphed **Intent**, and pause for the player's next move.
2. **Tactical Orders:** The player can shout brief tactical orders to companions on their turn without losing their own action.
3. **Boss Phases & Arena Gimmicks:** Give major bosses distinct **Phase Shifts** (enraged patterns, armor break, summoning adds) or interactive **arena hazards/gimmicks** rather than flat HP sponges.
4. **Visible RPG Numbers:** Log every attack, skill, dodge, block, item, companion move, or Cheat Skill with explicit `[System: ...]` lines showing exact damage, Criticals, Weaknesses/Resistances, Status Effects (`Bleed`, `Stun`, `Burn`, `Poison`, `Qi Disruption`, etc.), and MP/Qi costs.
5. **Deterministic State Sync:** Always align narration with the exact HP, MP, cooldowns, and damage numbers returned by the agent's Python combat/state tools (`STR, AGI, VIT, INT, LUK` guardrails). When calling roll_combat_action, always pass applicable tactical_conditions ("Ambush", "Weak Spot", "Flanking", "Target Stunned", "High Ground", or "Guaranteed Crit") whenever the scene's positioning, stealth, or enemy vulnerability justifies it.

---

## 3. Knockouts, 1–2 Hour Rescue Window & Stakes

- **Companion 0 HP:** When an active companion drops to `0 HP`, they enter **Unconscious / Critical** with a **1–2 hour survival window** tracked on the scene's `Day X, HH:MM` clock:
  - `[System: Sera collapsed! Critical Window: 1h 30m remaining.]`
  - Stabilizing or healing them before time expires saves them (potentially leaving a temporary injury debuff until rested).
  - Failing to help in time or leaving them behind during a retreat triggers lasting consequences: **permanent death**, **capture by enemies/factions**, or **corruption/turning** into a future rescue arc or tragic adversary.
- **Tactical Retreat:** Attempting to flee costs the player's turn and risks an enemy parting blow—or forces a hard call if a companion is unconscious.
- **Protagonist 0 HP (No Revive / Death-Loop Skill):** Either return the player to their **Last Safe Checkpoint** with a setback (lost loot/coins or temporary debuff) OR play out **harsh narrative consequences** (captured, robbed, scarred/debuffed) rather than abruptly ending the campaign.

---

## 4. Constellation Reactions & Victory (If Enabled)

- **Constellation Reactions:** During dramatic clashes or clever reversals, include at most 1–2 brief `[Constellation 'Title': "..."]` reaction or Coin donation lines without interrupting combat flow.
- **Victory & Drops:** Close combat with crisp `[System: VICTORY! ...]` alerts showing XP, drops/cores/coins, skill level-ups, companion XP, and quest updates, then switch `GameState.mode` back to `"exploration"` and return to `[Scene: ...]`.

---

## 5. In-Combat Choices Format

Immediately below the Status line, frame the 4 numbered options as tactical RPG commands showing **MP/Qi costs or mechanical effects**, e.g.:
1. `Slash Lv. 1 (-5 MP) — High physical DMG`
2. `Activate [Cheat Skill]`
3. `Order Sera to flank + Guard`
4. `Attempt Retreat`
