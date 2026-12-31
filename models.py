import re
from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema, WithJsonSchema
from typing_extensions import Annotated, Any, Literal, TypedDict
import ast
import json
import string

SubgenreKey = Literal[
    "tower_climber",
    "gates_hunters",
    "regressor_estate",
    "murim_martial",
    "magic_academy",
    "isekai_guild",
]

class Stats(TypedDict):
    STR: int
    AGI: int
    VIT: int
    INT: int
    LUK: int
    
def _coerce_currency_dict(value: Any) -> Any:
    """Coerces strings like '12 Copper Coins' into {'Copper Coins': 12}."""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text or text.lower() in {"none", "n/a", "nil", "empty", "0"}:
        return {}
    if text.startswith("{") and text.endswith("}"):
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            try:
                obj = ast.literal_eval(text)
            except (ValueError, SyntaxError):
                obj = None
        if isinstance(obj, dict):
            return obj

    parsed: dict[str, int] = {}
    parts = re.split(r"(?:,(?!\d{3}\b)|;|\band\b)", text, flags=re.IGNORECASE)
    for part in parts:
        seg = part.strip()
        if not seg:
            continue
        m_lead = re.match(r"^([\d,]+)\s+(.+)$", seg)
        m_trail = re.match(r"^(.+?)\s*[:=]\s*([\d,]+)$", seg)
        if m_lead:
            amount = int(m_lead.group(1).replace(",", ""))
            name = m_lead.group(2).strip()
        elif m_trail:
            name = m_trail.group(1).strip()
            amount = int(m_trail.group(2).replace(",", ""))
        else:
            return value  # Let Pydantic surface a clear validation error
        parsed[name] = parsed.get(name, 0) + amount
    return parsed or value

def clean_currency_name(raw: str) -> str:
    name = str(raw).replace("_", " ")
    name = re.sub(r"[^a-zA-Z' -]+", " ", name)  # drops quotes, digits, symbols
    name = " ".join(name.split()).strip(" '-")
    return string.capwords(name) or str(raw).strip()


def clean_item_name(raw: str) -> str:
    name = str(raw).replace("_", " ").replace('"', "")
    return " ".join(name.split()).strip(" '")


def _match_key(name: str) -> str:
    # ignores case, spaces, punctuation and a final "s"
    return re.sub(r"[^\w+]|_", "", name.casefold()).removesuffix("s")


def find_key(store: dict[str, int], name: str) -> str:
    return next((k for k in store if _match_key(k) == _match_key(name)), name)


def merge_names(store: dict[str, int], clean) -> dict[str, int]:
    merged: dict[str, int] = {}
    for raw, amount in store.items():
        key = find_key(merged, clean(raw))
        merged[key] = merged.get(key, 0) + amount
    return merged

class Skill(BaseModel):
    name: str
    description: str
    category: Literal["Active", "Passive"] 
    level: int = Field(
        default=1,
        ge=0,
        description="Skill level (>= 1), or 0 if unlevelable/unique.",
    )
    mp_cost: int = 0 # Always 0 for Passive; >= 0 for Active
    restriction_or_trigger: str = "None" # Covers item costs, thematic impact OR passive activation triggers

AttackElement = Literal["physical", "fire", "ice", "lightning", "wind", "earth", "water", "poison", "holy", "dark"]

class DamageBonus(BaseModel):
    element: Literal["all", "physical", "fire", "ice", "lightning", "wind", "earth", "water", "poison", "holy", "dark"]
    percent: int

class Gear(BaseModel):
    """Bonuses an item grants while equipped."""
    name: str
    STR: int = 0
    AGI: int = 0
    VIT: int = 0
    INT: int = 0
    LUK: int = 0
    damage_bonuses: list[DamageBonus] = Field(default_factory=list)

class Character(BaseModel):
    name: str
    age: str
    gender: str
    race: str = "Human"
    appearance: str
    origin_backstory: str
    personality_goal: str
    combat_style: str
    level: int = 1
    xp: int = 0
    max_xp: int = 100 
    hp: int = 100
    max_hp: int = 100
    mp: int = 100
    max_mp: int = 100
    stats: Stats = Field(default_factory=lambda: {"STR": 10, "AGI": 10, "VIT": 10, "INT": 10, "LUK": 10})
    skills: list[Skill] = Field(default_factory=list)
    status_effects: list[str] = Field(default_factory=list)
    effect_rounds: SkipJsonSchema[dict[str, int]] = Field(default_factory=dict)
    stat_points: SkipJsonSchema[int] = 0  # unspent level-up points
        
class InventoryItem(BaseModel):
    quantity: int = Field(default=1, ge=1)
    equipped: bool = False


# Gemini cannot express open-ended dicts, so it is shown a list of item objects
_INVENTORY_SCHEMA = {
    "type": "array",
    "description": "Items carried. Set equipped=true for gear being worn or wielded.",
    "items": {
        "type": "object",
        "properties": {"name": {"type": "string"}, "quantity": {"type": "integer"}, "equipped": {"type": "boolean"}},
        "required": ["name"],
    },
}


def _parse_inventory(value: Any) -> Any:
    """Accepts old saves ({name: qty} or [name]), item objects or text; returns {name: item}."""
    if isinstance(value, str):
        text = value.strip()
        if text.lower() in {"", "none", "n/a", "nil", "empty"}:
            return {}
        if text[0] in "[{":
            try:
                value = json.loads(text)
            except json.JSONDecodeError:
                return value
        else:
            value = [part.strip() for part in re.split(r"[,;]", text) if part.strip()]
    if isinstance(value, dict):
        value = [
            {"name": n, **(dict(v) if isinstance(v, (dict, InventoryItem)) else {"quantity": v})}
            for n, v in value.items()
        ]
    if not isinstance(value, list):
        return value
    items: dict[str, dict] = {}
    for entry in value:
        if isinstance(entry, str):
            m = re.match(r"^(\d+)\s*x?\s+(.+)$", entry.strip())
            entry = {"name": m[2], "quantity": int(m[1])} if m else {"name": entry}
        qty = int(entry.get("quantity", 1))
        if qty <= 0:
            continue
        item = items.setdefault(find_key(items, clean_item_name(entry["name"])), {"quantity": 0, "equipped": False})
        item["quantity"] += qty
        item["equipped"] = item["equipped"] or bool(entry.get("equipped"))
    return items


class Protagonist(Character):
    rank_title: str
    inventory: Annotated[dict[str, InventoryItem], WithJsonSchema(_INVENTORY_SCHEMA)] = Field(default_factory=dict)
    @field_validator("inventory", mode="before")
    @classmethod
    def parse_inventory(cls, value: Any) -> Any:
        return _parse_inventory(value)
    
    job_class: str = ""
    titles: list[str] = Field(default_factory=list)

    currencies: dict[str, int] = Field(
    default_factory=dict,
    description='Mapping of currency name to integer amount, e.g. {"Copper Coins": 12, "Gold": 5}. Pass a JSON object, not a string.',
    )
    @field_validator("currencies", mode="before")
    @classmethod
    def parse_currencies(cls, value: Any) -> Any:
        return _coerce_currency_dict(value)
    @field_validator("currencies")
    @classmethod
    def merge_currencies(cls, value):
        return merge_names(value, clean_currency_name)

class Companion(Character):
    bond_trust: int = 50  # 0-100 scale
    status: Literal["Active","Unconscious", "Captured", "Corrupted", "Deceased"] = "Active"
    active_party: bool = True  # Whether the companion is currently in the active party
    rescue_deadline: str = ""   # e.g., "Day 3, 14:00" if injured or missing
    equipped_items: list[str] = Field(
        default_factory=list,
        description="Names of gear this companion is wearing or wielding.",
    )
    @field_validator("rescue_deadline", mode="before")
    @classmethod
    def none_to_empty(cls, value: Any) -> Any:
        return value or ""

class Quest(BaseModel):
    title: str
    category: Literal["Main", "Side", "Support"]
    description: str
    objectives: list[str]
    currency_rewards: dict[str, int] = Field(
    default_factory=dict,
    description='Money only: currency name to integer amount, e.g. {"Copper Coins": 12, "Gold": 5}. Pass a JSON object, not a string.',
    )
    item_rewards: dict[str, int] = Field(
        default_factory=dict,
        description='Items only: item name to quantity, e.g. {"Health Potion": 2}. Pass a JSON object, not a string.',
    )
    @field_validator("currency_rewards", "item_rewards", mode="before")
    @classmethod
    def parse_rewards(cls, value: Any) -> Any:
        return _coerce_currency_dict(value)
    status: Literal["Active", "Completed", "Failed"] = "Active"
    deadline: str = ""  # e.g., "Day 5, 18:00" if time-sensitive
    assigned_members: list[str] = Field(default_factory=list) # Name of the protagonist or companion assigned to the quest

EnemyRange = Literal["Close", "Mid", "Far"]
DEFAULT_GUARD = 3


class Enemy(BaseModel):
    """A hostile still in the fight. Removed from GameState once slain or captured."""
    name: str
    level: int = 1
    rank: str = ""  # e.g. "E-Rank"
    tier: Literal["Regular", "Elite", "Boss"] = "Regular"
    count: int = Field(default=1, ge=1, description="Bodies in a swarm that shares one HP pool.")
    max_hp: int = Field(default=50, ge=1)
    hp: SkipJsonSchema[int] = 0
    max_mp: int = Field(default=0, ge=0)
    mp: SkipJsonSchema[int] = 0
    stats: Stats = Field(default_factory=lambda: {"STR": 10, "AGI": 10, "VIT": 10, "INT": 10, "LUK": 10})
    defense: int = 5
    max_guard: int = Field(default=0, ge=0, description="Guard/Stagger points. Elites and bosses get 3 if left at 0.")
    guard: SkipJsonSchema[int] = 0
    weakness: AttackElement | None = None
    weakness_discovered: SkipJsonSchema[bool] = False
    range: EnemyRange = "Mid"
    intent: str = Field(default="", description="Telegraphed next move.")
    phase: int = 1
    status_effects: list[str] = Field(default_factory=list)
    effect_rounds: SkipJsonSchema[dict[str, int]] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def fill_current_values(cls, data: Any) -> Any:
        """A newly spawned enemy starts with full HP, MP and Guard."""
        if not isinstance(data, dict):
            return data
        data = dict(data)
        if data.get("tier") in ("Elite", "Boss") and not data.get("max_guard"):
            data["max_guard"] = DEFAULT_GUARD
        data.setdefault("hp", data.get("max_hp", 50))
        data.setdefault("mp", data.get("max_mp", 0))
        data.setdefault("guard", data.get("max_guard", 0))
        return data

    @field_validator("stats", mode="before")
    @classmethod
    def fill_missing_stats(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {"STR": 10, "AGI": 10, "VIT": 10, "INT": 10, "LUK": 10, **value}
        return value


class EnemyUpdate(BaseModel):
    """A change to one enemy. Leave a field out to keep its current value."""
    name: str
    intent: str | None = None
    range: EnemyRange | None = None
    guard_damage: int = Field(default=0, ge=0)
    defense: int | None = None
    phase: int | None = None
    count: int | None = Field(default=None, ge=1)
    weakness_discovered: bool = False
    outcome: Literal["slain", "captured", "fled", "surrendered"] | None = None


class GameState(BaseModel):
    campaign_title: str
    primary_subgenre: SubgenreKey
    difficulty_tone: str
    mode: Literal["Exploration", "Combat"] = "Exploration"  # switches to "combat" during fights
    day: int = 1
    time_hhmm: str = "08:30"
    current_location: str
    last_safe_checkpoint: str
    protagonist: Protagonist
    recruited_roster: list[Companion] = Field(default_factory=list)
    quests: list[Quest] = Field(default_factory=list)
    gear_catalog: dict[str, Gear] = Field(default_factory=dict)  # item name -> bonuses
    chronicle_log: list[str] = Field(default_factory=list)
    enemies: list[Enemy] = Field(default_factory=list)  # only those still in the fight
    combat_round: int = 0  # 0 outside combat
    
class TurnResponse(BaseModel):
    narration: str = Field(default="", description="The GM reply for this turn.")
