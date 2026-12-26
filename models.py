import re
from pydantic import BaseModel, Field, field_validator
from typing_extensions import Any,Literal, TypedDict
import ast
import json
from collections import Counter
import string

SubgenreKey = Literal[
    "tower_climber",
    "gates_hunters",
    "constellation_stream",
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
    effect_rounds: dict[str, int] = Field(default_factory=dict)
        
class Protagonist(Character):
    rank_title: str
    inventory: dict[str, int] = Field(
        default_factory=dict,
        description='Item name to quantity, e.g. {"E-Rank Core": 2, "Rusty Sword": 1}.',
    )
    @field_validator("inventory", mode="before")
    @classmethod
    def parse_inventory(cls, value: Any) -> Any:
        if isinstance(value, list):  # converts saves made before this change
            return dict(Counter(value))
        return value
    @field_validator("inventory")
    @classmethod
    def merge_inventory(cls, value):
        return merge_names(value, clean_item_name)
    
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

class GameState(BaseModel):
    campaign_title: str
    primary_subgenre: SubgenreKey
    imported_mechanisms: list[SubgenreKey] = Field(default_factory=list)
    difficulty_tone: str
    mode: Literal["Exploration", "Combat"] = "Exploration"  # switches to "combat" during fights
    day: int = 1
    time_hhmm: str = "08:30"
    current_location: str
    last_safe_checkpoint: str
    protagonist: Protagonist
    recruited_roster: list[Companion] = Field(default_factory=list)
    quests: list[Quest] = Field(default_factory=list)
    chronicle_log: list[str] = Field(default_factory=list)
    
class TurnResponse(BaseModel):
    narration: str = Field(default="", description="Leave empty unless told the GM reply for this turn is empty.")
    currency_deltas: dict[str, int] = Field(
        default_factory=dict,
        description="Canonical currency gains/losses for this turn, e.g. {'System Coins': 15}.",
    )
    mode_override: Literal["Exploration", "Combat"] | None = Field(
        default=None,
        description="Only set if the turn explicitly ends combat ('Exploration') or enters it ('Combat').",
    )