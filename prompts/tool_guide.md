# Tool Guide: When to Call What

Call the tool in the same turn the event happens. Each tool's own description covers its arguments. In the state block, `stats`, `max_hp` and `max_mp` already include equipped gear, so never add gear bonuses yourself.

**Combat**
- A fight, ambush or duel starts, or reinforcements arrive: `spawn_enemies` before the first attack roll (it switches to Combat). If the state says Combat but `enemies` is empty, spawn them before anything else.
- An attack or damaging skill: `roll_combat_action`, using exact names from the state.
- Enemy intent, range, guard (after a successful stagger or trip), armor, boss phase or swarm size changes: `update_enemy`, one call for all enemies.
- An enemy is captured, flees, surrenders or dies without an attack roll: `update_enemy` with `outcome`. Enemies at 0 HP are removed automatically.
- A retreat, surrender or talk ends the fight with enemies still standing, or the fight is won: `update_scene_state(mode="Exploration")`.

**Characters**
- An uncertain action or saving throw: `roll_stat_check`.
- XP is earned (victory, capture, completed quest, hidden achievement): `update_character_vitals` with `xp_gain`, for the protagonist and each companion who took part. Rough scale: 15–30 per regular foe, 60+ for an elite, 150+ for a boss or major quest. Level-ups are automatic; nothing else awards XP.
- HP, MP or status changes outside an attack roll (freeform mana, potions, traps, hazards, rest, non-attack skills): `update_character_vitals`. Spending is negative, restoring is positive. Inside an attack, pass bonus mana as `extra_mp_cost` instead; never deduct twice.
- A permanent change to a stat or max HP/MP (boon, curse, absorption): `update_character_vitals` with `stat_changes`, `max_hp_delta` or `max_mp_delta`. One call can raise stats by at most 3 points in total. VIT and INT move max HP and MP on their own.
- A companion has unspent `stat_points` (just leveled up, or left over from an earlier turn): `allocate_companion_stats`, spending all of them to fit their combat style and personality.
- The protagonist has unspent `stat_points`: there is no tool for you. Tell the player to assign them in the sidebar.
- You need something the state block leaves out (backstory, appearance, skill descriptions, gear bonuses, finished quests, older events): `get_details`.
- A skill is learned, leveled, fused or lost: `manage_skill`.

**Items, party and world**
- Money, items, rank, class or titles change: `manage_inventory_and_currency`. Any coin you narrate, including Constellation donations, needs this call.
- Gear is put on, drawn, swapped or removed: `manage_equipment`.
- A job, contract, bounty or favor is accepted, even if nobody says "quest": `manage_quest` with `action="add"` and `quest={title, category, description, objectives, currency_rewards, item_rewards, deadline}`. Progress, completion or failure: `action="update"` with `title`. Completing a quest pays its listed rewards automatically, so never add them again.
- Someone joins: `recruit_companion`. Their bond, party slot or fate changes: `update_companion_status`.
- Time passes (travel, rest, waiting, a few minutes of action): `advance_time`.
- The location changes, a safe zone is reached, a major beat happens, or the player changes difficulty: `update_scene_state`.
