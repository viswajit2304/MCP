import asyncio
import argparse
import json
import random
import time
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import Tool, TextContent
import redis

# ─────────────────────────────────────────────
# UNO CONSTANTS
# ─────────────────────────────────────────────
COLORS = ["Red", "Yellow", "Green", "Blue"]
ACTION_CARDS = ["Skip", "Reverse", "Draw Two"]
WILD_CARDS = ["Wild", "Wild Draw Four"]


def build_deck():
    deck = []
    for color in COLORS:
        deck.append(f"{color} 0")
        for n in range(1, 10):
            deck.extend([f"{color} {n}"] * 2)
        for action in ACTION_CARDS:
            deck.extend([f"{color} {action}"] * 2)
    deck.extend(["Wild"] * 4)
    deck.extend(["Wild Draw Four"] * 4)
    random.shuffle(deck)
    return deck


# ─────────────────────────────────────────────
# GAME LOGIC
# ─────────────────────────────────────────────
class UnoGame:
    def __init__(self, game_id: str, player: str):
        self.game_id = game_id
        self.player = player
        self.opponent = "B" if player == "A" else "A"
        self.r = redis.Redis(host="localhost", port=6379, decode_responses=True)
        self.state_key = f"uno:game:{game_id}:state"
        self.event_channel = f"uno:game:{game_id}:events"

    # ── Redis helpers ──────────────────────────
    def _load(self):
        raw = self.r.get(self.state_key)
        return json.loads(raw) if raw else None

    def _save(self, state):
        """Save state AND publish event so waiting players are notified instantly."""
        self.r.set(self.state_key, json.dumps(state))
        self.r.publish(self.event_channel, json.dumps({
            "event": "move_made",
            "current_turn": state.get("current_turn"),
            "winner": state.get("winner"),
            "timestamp": time.time(),
        }))

    # ── New game initializer ───────────────────
    def init_game(self):
        deck = build_deck()
        hand_a = deck[:7]
        hand_b = deck[7:14]
        draw_pile = deck[14:]

        while draw_pile[0].startswith("Wild"):
            random.shuffle(draw_pile)

        top_card = draw_pile.pop(0)
        color = top_card.split()[0] if not top_card.startswith("Wild") else random.choice(COLORS)

        state = {
            "hands": {"A": hand_a, "B": hand_b},
            "draw_pile": draw_pile,
            "discard_pile": [top_card],
            "current_color": color,
            "current_turn": "A",
            "winner": None,
            "last_move": None,
        }
        self._save(state)
        return state

    def get_or_init(self):
        state = self._load()
        if state is None:
            if self.player == "A":
                state = self.init_game()
            else:
                raise RuntimeError("Game not initialized yet. Player A must connect first.")
        return state

    # ── Card helpers ───────────────────────────
    def _get_card_color(self, card):
        for c in COLORS:
            if card.startswith(c):
                return c
        return None

    def _get_card_value(self, card):
        parts = card.split(" ", 1)
        return parts[1] if len(parts) > 1 else card

    def can_play(self, card, top_card, current_color):
        if card.startswith("Wild"):
            return True
        card_color = self._get_card_color(card)
        card_value = self._get_card_value(card)
        top_value = self._get_card_value(top_card)
        return card_color == current_color or card_value == top_value

    # ── Apply card effects ─────────────────────
    def _apply_card(self, state, card, chosen_color=None):
        value = self._get_card_value(card)
        next_player = "B" if state["current_turn"] == "A" else "A"

        if card.startswith("Wild"):
            state["current_color"] = chosen_color or "Red"
            if value == "Draw Four":
                self._draw_cards(state, next_player, 4)
                next_player = state["current_turn"]  # skip opponent
        elif value in ("Skip", "Reverse"):
            state["current_color"] = self._get_card_color(card)
            next_player = state["current_turn"]  # 2-player: same player goes again
        elif value == "Draw Two":
            state["current_color"] = self._get_card_color(card)
            self._draw_cards(state, next_player, 2)
            next_player = state["current_turn"]  # skip opponent
        else:
            state["current_color"] = self._get_card_color(card)

        state["current_turn"] = next_player

    def _draw_cards(self, state, player, count):
        for _ in range(count):
            if not state["draw_pile"]:
                top = state["discard_pile"][-1]
                state["draw_pile"] = state["discard_pile"][:-1]
                random.shuffle(state["draw_pile"])
                state["discard_pile"] = [top]
            if state["draw_pile"]:
                state["hands"][player].append(state["draw_pile"].pop(0))

    # ── MCP Tool: status ───────────────────────
    def status(self):
        state = self.get_or_init()
        hand = state["hands"][self.player]
        top_card = state["discard_pile"][-1]
        winner = state.get("winner")

        hand_str = "\n".join(f" {i+1}. {card}" for i, card in enumerate(hand))

        if winner:
            turn_status = f"GAME OVER - Player {winner} wins!"
        elif state["current_turn"] == self.player:
            turn_status = "YOUR TURN"
        else:
            turn_status = f"Waiting for Player {self.opponent}..."

        return (
            f"=== Your Hand ===\n{hand_str}\n\n"
            f"=== Table ===\n"
            f"Top card: {top_card}\n"
            f"Current color: {state['current_color']}\n"
            f"Draw pile: {len(state['draw_pile'])} cards\n"
            f"Opponent has: {len(state['hands'][self.opponent])} cards\n\n"
            f"Status: {turn_status}"
        )

    # ── MCP Tool: play ─────────────────────────
    def play(self, card_index: int, chosen_color: str = None):
        state = self.get_or_init()

        if state.get("winner"):
            return f"Game is already over. Player {state['winner']} won!"
        if state["current_turn"] != self.player:
            return f"Error: It is not your turn. Waiting for Player {self.opponent}."

        hand = state["hands"][self.player]
        if card_index < 1 or card_index > len(hand):
            return f"Error: Invalid card index {card_index}. You have {len(hand)} cards."

        card = hand[card_index - 1]
        top_card = state["discard_pile"][-1]

        if not self.can_play(card, top_card, state["current_color"]):
            return (
                f"Error: Cannot play '{card}' on '{top_card}' "
                f"(current color: {state['current_color']})."
            )
        if card.startswith("Wild") and not chosen_color:
            return "Error: You must specify a color when playing a Wild card (Red/Yellow/Green/Blue)."
        if chosen_color and chosen_color not in COLORS:
            return f"Error: Invalid color '{chosen_color}'. Choose from: {', '.join(COLORS)}."

        hand.pop(card_index - 1)
        state["discard_pile"].append(card)
        state["last_move"] = {
            "player": self.player, "action": "play",
            "card": card, "chosen_color": chosen_color,
            "timestamp": time.time(),
        }

        if not hand:
            state["winner"] = self.player
            state["current_turn"] = None
            self._save(state)
            return f"You played '{card}'. UNO! You WIN! 🎉"

        self._apply_card(state, card, chosen_color)
        self._save(state)

        result = f"You played '{card}'."
        if chosen_color:
            result += f" Color changed to {chosen_color}."
        value = self._get_card_value(card)
        if value in ("Skip", "Reverse"):
            result += " Opponent's turn is skipped!"
        elif value == "Draw Two":
            result += " Opponent draws 2 cards and is skipped!"
        elif value == "Draw Four":
            result += f" Opponent draws 4 cards and is skipped! Color: {chosen_color}."
        result += f" Cards remaining: {len(hand)}."
        return result

    # ── MCP Tool: draw ─────────────────────────
    def draw(self):
        state = self.get_or_init()

        if state.get("winner"):
            return f"Game is already over. Player {state['winner']} won!"
        if state["current_turn"] != self.player:
            return f"Error: It is not your turn. Waiting for Player {self.opponent}."

        self._draw_cards(state, self.player, 1)
        drawn_card = state["hands"][self.player][-1]
        state["current_turn"] = self.opponent
        state["last_move"] = {
            "player": self.player, "action": "draw",
            "card": None, "timestamp": time.time(),
        }
        self._save(state)
        return f"You drew: '{drawn_card}'. Turn passes to Player {self.opponent}."

    # ── MCP Tool: wait (NEW - Part 4) ──────────
    def wait(self, timeout: int = 60) -> str:
        """Block until it is this player's turn using Redis Pub/Sub."""
        state = self._load()
        if state is None:
            return "Error: Game not initialized yet."

        # Already our turn — return immediately
        if state.get("winner"):
            return f"GAME OVER: Player {state['winner']} wins!"
        if state["current_turn"] == self.player:
            top = state["discard_pile"][-1]
            return f"It is already your turn! Top card: {top}, Color: {state['current_color']}"

        # Subscribe and block until notified
        pubsub = self.r.pubsub()
        pubsub.subscribe(self.event_channel)

        deadline = time.time() + timeout
        try:
            while time.time() < deadline:
                message = pubsub.get_message(timeout=1.0)
                if message and message["type"] == "message":
                    state = self._load()
                    if state.get("winner"):
                        return f"GAME OVER: Player {state['winner']} wins!"
                    if state["current_turn"] == self.player:
                        top = state["discard_pile"][-1]
                        return (
                            f"It is now your turn! "
                            f"Top card: {top}, Color: {state['current_color']}"
                        )
            return "Timeout: opponent has not moved yet. Try again."
        finally:
            pubsub.unsubscribe()
            pubsub.close()


# ─────────────────────────────────────────────
# ARGUMENT PARSING
# ─────────────────────────────────────────────
parser = argparse.ArgumentParser()
parser.add_argument("--game", required=True, help="Unique game ID")
parser.add_argument("--player", required=True, choices=["A", "B"], help="Player identifier")
args, _ = parser.parse_known_args()

# ─────────────────────────────────────────────
# GLOBAL GAME INSTANCE & MCP SERVER
# ─────────────────────────────────────────────
game = UnoGame(game_id=args.game, player=args.player)
server = Server("uno")


# ─────────────────────────────────────────────
# MCP TOOL DEFINITIONS
# ─────────────────────────────────────────────
@server.list_tools()
async def list_game_commands():
    return [
        Tool(
            name="status",
            description="Display the current state of the UNO game: your hand, table state, and whose turn it is.",
            inputSchema={"type": "object", "properties": {}, "required": []},
        ),
        Tool(
            name="play",
            description=(
                "Play a card from your hand by its 1-based index. "
                "For Wild cards, you must also provide a chosen_color (Red/Yellow/Green/Blue)."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "card_index": {
                        "type": "integer",
                        "description": "1-based index of the card in your hand to play.",
                    },
                    "chosen_color": {
                        "type": "string",
                        "description": "Required for Wild cards. One of: Red, Yellow, Green, Blue.",
                        "enum": ["Red", "Yellow", "Green", "Blue"],
                    },
                },
                "required": ["card_index"],
            },
        ),
        Tool(
            name="draw",
            description="Draw a card from the draw pile. Your turn then passes to the opponent.",
            inputSchema={"type": "object", "properties": {}, "required": []},
        ),
        Tool(
            name="wait",
            description=(
                "Block and wait until it is your turn. Uses Redis Pub/Sub for instant notification. "
                "Call this instead of polling status repeatedly when it is not your turn."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "timeout": {
                        "type": "integer",
                        "description": "Max seconds to wait before timing out (default: 60).",
                        "default": 60,
                    }
                },
                "required": [],
            },
        ),
    ]


# ─────────────────────────────────────────────
# MCP TOOL HANDLER
# ─────────────────────────────────────────────
@server.call_tool()
async def handle_command(name: str, arguments: dict):
    args_dict = arguments or {}
    try:
        if name == "status":
            result = game.status()
        elif name == "play":
            card_index = args_dict.get("card_index")
            chosen_color = args_dict.get("chosen_color")
            if card_index is None:
                result = "Error: 'card_index' is required."
            else:
                result = game.play(int(card_index), chosen_color)
        elif name == "draw":
            result = game.draw()
        elif name == "wait":
            timeout = int(args_dict.get("timeout", 60))
            # Run blocking wait in a thread so it doesn't block the async event loop
            result = await asyncio.get_event_loop().run_in_executor(
                None, game.wait, timeout
            )
        else:
            result = f"Error: Unknown tool '{name}'."
    except Exception as e:
        result = f"Error: {str(e)}"

    return [TextContent(type="text", text=result)]


# ─────────────────────────────────────────────
# ENTRY POINT
# ─────────────────────────────────────────────
async def main():
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            server.create_initialization_options(),
        )


if __name__ == "__main__":
    asyncio.run(main())