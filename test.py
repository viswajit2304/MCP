"""
Test script for the UNO MCP server.

To run this test:
1. Make sure you have the MCP server dependencies installed
2. Run the test script:
   python test.py

This will start the MCP server as 2 subprocesses and simulate a two person
game. Both players should:
- Play cards and draw from the deck
- Play several rounds
- Display the game state for each of them.
"""
import asyncio
import json
import sys
import time


# ─────────────────────────────────────────────
# MCP CLIENT HELPER
# ─────────────────────────────────────────────
class MCPClient:
    """Async wrapper around an MCP stdio server subprocess."""

    def __init__(self, player: str, game_id: str):
        self.player = player
        self.game_id = game_id
        self.process = None
        self._request_id = 0

    async def start(self):
        """Start the MCP server subprocess."""
        self.process = await asyncio.create_subprocess_exec(
            sys.executable, "main.py",
            "--game", self.game_id,
            "--player", self.player,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await self._initialize()
        print(f"[Player {self.player}] MCP server started.")

    async def stop(self):
        """Terminate the subprocess."""
        if self.process:
            self.process.terminate()
            await self.process.wait()
            print(f"[Player {self.player}] MCP server stopped.")

    def _next_id(self):
        self._request_id += 1
        return self._request_id

    async def _send(self, method: str, params: dict, request_id: int):
        """Send a JSON-RPC message to the subprocess stdin."""
        message = json.dumps({
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": params,
        }) + "\n"
        self.process.stdin.write(message.encode())
        await self.process.stdin.drain()

    async def _recv(self, request_id: int, timeout: float = 10.0):
        """Read lines from stdout until we get a response matching request_id."""
        deadline = asyncio.get_event_loop().time() + timeout
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                raise TimeoutError(f"Timed out waiting for response id={request_id}")
            try:
                line = await asyncio.wait_for(
                    self.process.stdout.readline(), timeout=remaining
                )
            except asyncio.TimeoutError:
                raise TimeoutError(f"Timed out waiting for response id={request_id}")
            if not line:
                continue
            try:
                resp = json.loads(line.decode().strip())
                if resp.get("id") == request_id:
                    return resp
            except json.JSONDecodeError:
                continue

    async def _initialize(self):
        """Perform the MCP initialization handshake."""
        req_id = self._next_id()
        await self._send("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "test-client", "version": "1.0"},
        }, req_id)
        await self._recv(req_id)

        # Send initialized notification (no ID for notifications)
        notif = json.dumps({
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
            "params": {},
        }) + "\n"
        self.process.stdin.write(notif.encode())
        await self.process.stdin.drain()

    async def call_tool(self, name: str, arguments: dict = None) -> str:
        """Call an MCP tool and return the text result."""
        req_id = self._next_id()
        await self._send("tools/call", {
            "name": name,
            "arguments": arguments or {},
        }, req_id)
        resp = await self._recv(req_id)

        if "result" in resp:
            content = resp["result"].get("content", [])
            if content:
                return content[0].get("text", "")
        if "error" in resp:
            return f"ERROR: {resp['error']}"
        return str(resp)

    async def status(self) -> str:
        return await self.call_tool("status")

    async def play(self, card_index: int, chosen_color: str = None) -> str:
        args = {"card_index": card_index}
        if chosen_color:
            args["chosen_color"] = chosen_color
        return await self.call_tool("play", args)

    async def draw(self) -> str:
        return await self.call_tool("draw")


# ─────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────
def print_section(title: str):
    print(f"\n{'='*50}")
    print(f"  {title}")
    print(f"{'='*50}")


def parse_hand(status_text: str) -> list[str]:
    """Extract the list of cards from a status string."""
    cards = []
    in_hand = False
    for line in status_text.splitlines():
        if "=== Your Hand ===" in line:
            in_hand = True
            continue
        if "=== Table ===" in line:
            break
        if in_hand and line.strip():
            # Lines look like " 1. Red 5"
            parts = line.strip().split(". ", 1)
            if len(parts) == 2:
                cards.append(parts[1])
    return cards


def parse_top_card(status_text: str) -> str:
    for line in status_text.splitlines():
        if line.startswith("Top card:"):
            return line.replace("Top card:", "").strip()
    return ""


def parse_current_color(status_text: str) -> str:
    for line in status_text.splitlines():
        if line.startswith("Current color:"):
            return line.replace("Current color:", "").strip()
    return ""


def is_game_over(status_text: str) -> bool:
    return "GAME OVER" in status_text


def find_playable_card(hand: list[str], top_card: str, current_color: str):
    """
    Find the first playable card index (1-based).
    Returns (index, card, chosen_color) or None.
    """
    colors = ["Red", "Yellow", "Green", "Blue"]
    top_value = top_card.split(" ", 1)[1] if " " in top_card else top_card

    for i, card in enumerate(hand):
        if card.startswith("Wild"):
            # Always playable — pick the most common color in hand
            color_counts = {c: sum(1 for h in hand if h.startswith(c)) for c in colors}
            chosen = max(color_counts, key=color_counts.get)
            return (i + 1, card, chosen)

        card_color = card.split()[0]
        card_value = card.split(" ", 1)[1] if " " in card else card

        if card_color == current_color or card_value == top_value:
            return (i + 1, card, None)

    return None  # No playable card found


# ─────────────────────────────────────────────
# MAIN TEST
# ─────────────────────────────────────────────
async def test_uno():
    game_id = f"test_{int(time.time())}"
    print(f"\n🃏 UNO MCP Server Test")
    print(f"   Game ID : {game_id}")
    print(f"   Players : A vs B")

    player_a = MCPClient("A", game_id)
    player_b = MCPClient("B", game_id)

    await player_a.start()
    await player_b.start()

    try:
        # ── Initial State ──────────────────────
        print_section("Initial Game State")
        status_a = await player_a.status()
        print(f"[Player A]\n{status_a}")
        status_b = await player_b.status()
        print(f"\n[Player B]\n{status_b}")

        # ── Simulate up to 30 rounds ───────────
        print_section("Game Play")
        round_num = 0
        max_rounds = 30
        game_over = False

        while round_num < max_rounds and not game_over:
            round_num += 1
            print(f"\n--- Round {round_num} ---")

            for player, client in [("A", player_a), ("B", player_b)]:
                # Get current status
                status = await client.status()

                # Check if it's this player's turn
                if "YOUR TURN" not in status:
                    print(f"[Player {player}] Waiting for opponent...")
                    continue

                hand = parse_hand(status)
                top_card = parse_top_card(status)
                current_color = parse_current_color(status)

                print(f"[Player {player}] Hand: {hand}")
                print(f"[Player {player}] Top card: {top_card} | Color: {current_color}")

                # Try to play a card
                playable = find_playable_card(hand, top_card, current_color)

                if playable:
                    idx, card, chosen_color = playable
                    if chosen_color:
                        result = await client.play(idx, chosen_color)
                    else:
                        result = await client.play(idx)
                    print(f"[Player {player}] ▶ Played '{card}': {result}")
                else:
                    # No playable card — draw
                    result = await client.draw()
                    print(f"[Player {player}] ↓ Drew a card: {result}")

                # Check for game over
                final_status = await client.status()
                if is_game_over(final_status):
                    game_over = True
                    break

            if game_over:
                break

        # ── Final State ────────────────────────
        print_section("Final Game State")
        final_a = await player_a.status()
        final_b = await player_b.status()
        print(f"[Player A]\n{final_a}")
        print(f"\n[Player B]\n{final_b}")

        # ── Assertions ─────────────────────────
        print_section("Test Assertions")

        winner_found = "GAME OVER" in final_a or "GAME OVER" in final_b
        if winner_found:
            print("✅ PASS: Game ended with a winner.")
        else:
            print(f"⚠️  NOTE: Game did not finish within {max_rounds} rounds (may need more rounds).")

        hand_a = parse_hand(final_a)
        hand_b = parse_hand(final_b)

        if "Player A wins" in final_a or "Player A wins" in final_b:
            assert len(hand_a) == 0, "Winner A should have 0 cards"
            print("✅ PASS: Player A won with 0 cards.")
        elif "Player B wins" in final_a or "Player B wins" in final_b:
            assert len(hand_b) == 0, "Winner B should have 0 cards"
            print("✅ PASS: Player B won with 0 cards.")

        print(f"\n📊 Summary:")
        print(f"   Rounds played : {round_num}")
        print(f"   Player A cards: {len(hand_a)}")
        print(f"   Player B cards: {len(hand_b)}")
        print(f"   Game over     : {game_over}")

    finally:
        await player_a.stop()
        await player_b.stop()


async def main():
    """Main test function."""
    await test_uno()


if __name__ == "__main__":
    asyncio.run(main())