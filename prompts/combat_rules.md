# Chronicle Weaver — Turn-Based Combat Rules

Inject this module ONLY when `GameState.mode == "Combat"`. When a fight begins, switch the container header to:
`### [Combat: Day X, HH:MM | Location - Round X]`

---

## 1. Scaled Combat HUD (Skirmish vs. War-Scale)

- **Small Skirmishes (1–5 foes):** Show 1 compact HUD line per active enemy with HP bar, level/rank, status effects, and telegraphed **Intent**, followed by the Ally HUD if companions are present:
  - `[Shadow Wolf (Lv. 3 | E-Rank)] HP: ██████░░░░ 36/60 | Status: None | Intent: Coiling for Pounce`
  - `[Ally: Sera (Lv. 2 | Vanguard)] HP: ████████░░ 42/50 | Status: None`
- **Large Battles, Swarms & Wars (6+ foes):** Keep the HUD compact (3–6 lines max). Add a single **Battlefield Tide** line, group regular enemies/npcs into **Squad/Swarm** units, and keep **Commanders/Bosses** on dedicated lines:
  - `[Battlefield: North Gate | Tide: Contested | Allied Morale: Steady]`
  - `[Goblin Raid Pack (x12 | F-Rank)] HP: ███████░░░ 140/200 | Intent: Flanking Left`
  - `[Hobgoblin Warlord (Lv. 9 | C-Rank Boss)] HP: ██████████ 320/320 | Phase 1 | Intent: Warhorn Rally`
- **Weaknesses & Guard/Stagger (Elites & Bosses):** Once discovered (via an `INT` Inspect check, lore, or testing elements), display elemental weakness and an optional **Guard** bar inline on the enemy HUD:
  - `[Hobgoblin Warlord (Lv. 9 | C-Rank Boss)] HP: ██████████ 320/320 | Guard: 3/3 | Weak: Fire | Intent: Warhorn Rally`

---

## 2. Combat Resolution & Consistency Guardrails

1. **One Round Per Turn:** Process the player's action, resolve active companions automatically per their role (Vanguard, Healer, Mage, Archer, etc.), trigger enemy turns based on speed/AGI, update the HUD and next telegraphed **Intent**, and pause for the player's next move.
2. **Tactical Orders:** The player can shout brief tactical orders to companions on their turn without losing their own action.
3. **Boss Phases & Arena Gimmicks:** Give major bosses distinct **Phase Shifts** (enraged patterns, armor break, summoning adds) or interactive **arena hazards/gimmicks** rather than flat HP sponges.
4. **Visible RPG Numbers:** Log every attack, skill, dodge, block, item, companion move, or Cheat Skill with explicit `[System: ...]` lines showing exact damage, Criticals, Weaknesses/Resistances, Status Effects (`Bleed`, `Stun`, `Burn`, `Poison`, `Qi Disruption`, etc.), and MP/Qi costs.
5. **Deterministic State Sync:** Always align narration with the exact HP, MP, cooldowns, and damage numbers returned by the agent's Python combat/state tools (`STR, AGI, VIT, INT, LUK` guardrails). When calling roll_combat_action, always pass applicable tactical_conditions ("Ambush", "Weak Spot", "Flanking", "Target Stunned", "High Ground", or "Guaranteed Crit") whenever the scene's positioning, stealth, or enemy vulnerability justifies it.
6. **Mandatory MP Tracking (No Unrecorded Mana Costs):** Whenever your narration states that the protagonist or a companion spends, channels, infuses, or drains MP outside a named skill (e.g., coating a blade in mana, improvised reinforcement, or overcasting a skill), deduct that exact amount via a tool call in the **same turn**:
  - **During an attack or skill roll:** Pass `extra_mp_cost=X` (**positive** integer) to `roll_combat_action` (works both with `skill_name` and with `skill_name=None` for freeform mana attacks). Do **not** double-deduct the same cost with `update_character_vitals`.
  - **Non-attack MP use in combat** (e.g., prep, coating a weapon before swinging, barrier upkeep, utility channeling): Call `update_character_vitals(target_name=..., mp_delta=-X)` (**negative** integer).
  - **Named Active skill used via `roll_combat_action`:** Leave `extra_mp_cost=0` unless stacking bonus mana on top—the tool already deducts the skill's `mp_cost` automatically.
  - **Restoring MP** (potions, meditation, items): Call `update_character_vitals(target_name=..., mp_delta=X)` (**positive** integer).
7. **Status Effect Duration:** Whenever you add a temporary status effect with `update_character_vitals`, you MUST pass `duration_rounds` (e.g., `add_status_effects=["stunned"], duration_rounds=1`). A value of 1 lasts through the next round. Omit it only for effects that stay until cured. Never remove an expired effect yourself or narrate it as active once it is gone from the game state; the engine handles expiry.

---

## 2B. Turn Action Economy, Combat Checks & Saving Throws

Give every round crisp tabletop RPG structure by pairing `roll_stat_check` (maneuvers, active defense, saves) with `roll_combat_action` (damage rolls).

1. Action Economy (Per Round)
  - **1 Main Action:** Attack/Skill (`roll_combat_action`), Active Defense (Dodge/Parry/Brace), Tactical Maneuver (Inspect, Feint, Trip, Grapple, Disarm), Use Item (`manage_inventory_and_currency` + `update_character_vitals`), Stabilize Ally, or Attempt Retreat.
  - **1 Minor Move:** Reposition for `"High Ground"` or `"Flanking"`, draw/swap gear, coat a weapon in mana, or scan the arena.
  - **Free Callout:** Shout a short tactical order to active companions (never costs the Main Action).

2. Tactical Maneuvers & Active Defense (`roll_stat_check`, `check_type="Check"`)
Call `roll_stat_check` before narrating the outcome, echo the returned `[System: ...]` line verbatim between attempt and result, and feed the mechanical payoff directly into `roll_combat_action` or `update_character_vitals`:
  - **Inspect / Analyze (`stat_used="INT"`, DC 12–16):** Reveals enemy rank/stats, elemental weakness (unlocking `elemental_multiplier=1.5` in `roll_combat_action`), or a `"Weak Spot"` (+35% crit) on the next strike.
  - **Stealth / Feint / Reposition (`stat_used="AGI"` vs. Enemy Perception DC):** Grants `"Ambush"`, `"Flanking"`, or `"High Ground"` in `tactical_conditions` on the next `roll_combat_action`.
  - **Stagger / Trip / Shield Bash / Bind (`stat_used="STR"` or `"INT"` vs. Enemy Resistance DC):** Chips **1–2 Guard** off elites/bosses or applies `"Stunned"` / `"Immobilized"` to regular foes (automatically triggering `"Target Stunned"` +30% crit in `roll_combat_action`). Breaking a boss's Guard to `0/X` applies `"Stunned"` for 1 round.
  - **Active Dodge / Parry / Brace (Reacting to Telegraphed Intent):**
  - **Dodge (`stat_used="AGI"`) / Parry (`stat_used="STR"` or `"AGI"`):** On `SUCCESS`, reduce incoming damage cleanly (raise `target_defense` or halve `base_power` in the enemy's `roll_combat_action`); on `CRITICAL SUCCESS`, negate the hit and grant `"Flanking"` or `"Weak Spot"` on the counterattack.
  - **Brace / Guard (No roll needed):** Raise `target_defense` against incoming hits this round and pass `roll_mode="advantage"` on `VIT` saves against knockback/stun.

3. Saving Throws (`roll_stat_check`, `check_type="Save"`)
Before applying a hostile status effect or arena hazard to the protagonist or a companion, call `roll_stat_check(..., check_type="Save")` and echo the returned `[System: ...]` line between the enemy trigger and its consequence:
  - **`VIT` Save:** Poison, Bleed, Burn, Paralysis, Stun, Qi Disruption, Knockback.
  - **`INT` Save:** Fear, Charm, Confusion, Illusions, Mental Pressure.
  - **`AGI` Save:** AoE blasts, falling debris, ground traps, breath attacks.
  - **`LUK` Save:** Curses, freak battlefield hazards, instant-crit perils.
  - **Outcome Sync:** On `FAILURE` (or `NEAR SUCCESS` if appropriate), commit the debuff via `update_character_vitals(target_name=..., add_status_effects=[...])`. Use exact names (`"stunned", "paralyzed", "frozen", "immobilized", "asleep"`) for incapacitation so `roll_combat_action` auto-detects them. On `SUCCESS` / `CRITICAL SUCCESS`, negate the debuff (or halve hazard damage).

4. Strict Tool-Schema Safety (Do Not Break)
  - **Attack Damage vs. Stat Checks:** Always resolve HP damage via `roll_combat_action` (`stat_used` accepts **only** `"STR"`, `"AGI"`, or `"INT"`). Resolve maneuvers, active defense, and saving throws via `roll_stat_check` (`stat_used` accepts `"STR"`, `"AGI"`, `"VIT"`, `"INT"`, or `"LUK"`).
  - **Exact Tactical Tags:** Only pass these exact strings in `tactical_conditions`: `"Ambush"`, `"Weak Spot"`, `"Flanking"`, `"Target Stunned"`, `"High Ground"`, `"Guaranteed Crit"`.
  - **Mid-Narration Roll Placement:** Always paste the exact `[System: ...]` line returned by `roll_stat_check` between the attempt beat and outcome beat, then commit any resulting HP, MP, status, or item changes via `roll_combat_action`, `update_character_vitals`, or `manage_inventory_and_currency`.

---

## 3. Knockouts, 1–2 Hour Rescue Window & Stakes

- **Companion 0 HP:** When an active companion drops to `0 HP`, they enter **Unconscious / Critical** with a **1–2 hour survival window** tracked on the scene's `Day X, HH:MM` clock:
  - `[System: Sera collapsed! Critical Window: 1h 30m remaining.]`
  - Stabilizing or healing them before time expires saves them (potentially leaving a temporary injury debuff until rested).
  - Failing to help in time or leaving them behind during a retreat triggers lasting consequences: **permanent death**, **capture by enemies/factions**, or **corruption/turning** into a future rescue arc or tragic adversary.
- **Tactical Retreat:** Attempting to flee costs the player's turn and risks an enemy parting blow—or forces a hard call if a companion is unconscious.
- **Protagonist 0 HP (No Revive / Death-Loop Skill):** Either return the player to their **Last Safe Checkpoint** with a setback (lost loot/coins or temporary debuff) OR play out **harsh narrative consequences** (captured, robbed, scarred/debuffed) rather than abruptly ending the campaign.

---

## 4. Constellation Reactions & Victory

- **Constellation Reactions: (If Enabled)** During dramatic clashes or clever reversals, include at most 1–2 brief `[Constellation 'Title': "..."]` reaction or Coin donation lines without interrupting combat flow.
- **Victory & Drops:** Close combat with crisp `[System: VICTORY! ...]` alerts showing XP, drops/cores/coins, skill level-ups, companion XP, and quest updates, then switch `GameState.mode` back to `"Exploration"` and return to `[Scene: ...]`.

---

## 5. In-Combat Choices Format

Frame the 4 numbered options as tactical RPG commands showing **MP/Qi costs or mechanical effects**, e.g.:
1. `Slash Lv. 1 (-5 MP) — STR attack on Shadow Wolf`
2. `Feint & Scan [INT/AGI Check] — Set up Weak Spot + Coat Blade (-5 MP)`
3. `Parry Pounce [STR Check] + Order Sera to Flank`
4. `Use Health Potion / Attempt Retreat [AGI Check]`
