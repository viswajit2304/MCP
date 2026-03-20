#!/bin/bash
# run_wait_test.sh — Part 3: Automated two-player game simulation using the wait tool
# Simulates Player A and Player B playing UNO using MCP tools + Redis Pub/Sub wait

GAME_ID="waitgame_$(date +%s)"
PYTHON=python3

echo "============================================"
echo "  UNO MCP — run_wait_test.sh"
echo "  Game ID: $GAME_ID"
echo "============================================"
echo ""

# Flush any old game state
redis-cli DEL "uno:game:$GAME_ID:state" > /dev/null
echo "✅ Redis state cleared."
echo ""

# ── Helper: send MCP JSON-RPC and extract result text ──────────────────────
mcp_call() {
    local PLAYER=$1
    local METHOD=$2
    local PARAMS=$3

    printf '%s\n%s\n%s\n' \
        '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"test","version":"1.0"}}}' \
        '{"jsonrpc":"2.0","method":"notifications/initialized","params":{}}' \
        "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"$METHOD\",\"params\":$PARAMS}" \
    | $PYTHON main.py --game="$GAME_ID" --player="$PLAYER" 2>/dev/null \
    | grep '"id":2' \
    | python3 -c "import sys,json; r=json.load(sys.stdin); print(r['result']['content'][0]['text'])"
}

# ── Run the automated game using Python (handles wait tool properly) ────────
cat << 'EOF' > /tmp/wait_test_runner.py
import asyncio
import json
import sys
import os

GAME_ID = sys.argv[1]
PYTHON = sys.executable

class MCPClient:
    def __init__(self, game_id, player):
        self.game_id = game_id
        self.player = player
        self.proc = None
        self._req_id = 0

    async def start(self):
        self.proc = await asyncio.create_subprocess_exec(
            PYTHON, "main.py",
            "--game", self.game_id,
            "--player", self.player,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        await self._handshake()

    async def _send(self, method, params):
        self._req_id += 1
        msg = json.dumps({"jsonrpc": "2.0", "id": self._req_id, "method": method, "params": params}) + "\n"
        self.proc.stdin.write(msg.encode())
        await self.proc.stdin.drain()
        while True:
            line = await self.proc.stdout.readline()
            if not line:
                continue
            resp = json.loads(line.decode())
            if resp.get("id") == self._req_id:
                return resp

    async def _handshake(self):
        await self._send("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1.0"},
        })
        self.proc.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized","params":{}}\n')
        await self.proc.stdin.drain()

    async def call_tool(self, name, args=None):
        resp = await self._send("tools/call", {"name": name, "arguments": args or {}})
        return resp["result"]["content"][0]["text"]

    async def close(self):
        if self.proc:
            self.proc.stdin.close()
            await self.proc.wait()


def parse_state(status_text):
    """Extract hand size and turn info from status text."""
    lines = status_text.splitlines()
    hand = []
    for line in lines:
        line = line.strip()
        if line and line[0].isdigit() and ". " in line:
            hand.append(line)
    is_my_turn = "Status: YOUR TURN" in status_text
    game_over = "GAME OVER" in status_text
    return hand, is_my_turn, game_over


def find_playable_card(status_text):
    """Find first playable card index from status (simple heuristic)."""
    lines = status_text.splitlines()
    top_card = ""
    current_color = ""
    hand_cards = []

    for line in lines:
        if line.startswith("Top card:"):
            top_card = line.replace("Top card:", "").strip()
        elif line.startswith("Current color:"):
            current_color = line.replace("Current color:", "").strip()
        elif line.strip() and line.strip()[0].isdigit() and ". " in line:
            parts = line.strip().split(". ", 1)
            if len(parts) == 2:
                hand_cards.append((int(parts[0]), parts[1]))

    top_value = top_card.split(" ", 1)[1] if " " in top_card else top_card

    for idx, card in hand_cards:
        if card.startswith("Wild"):
            return idx, "Red"  # Always choose Red for wilds in test
        card_color = card.split(" ")[0]
        card_value = card.split(" ", 1)[1] if " " in card else card
        if card_color == current_color or card_value == top_value:
            return idx, None

    return None, None  # Must draw


async def simulate_player(mcp, label, max_turns=30):
    """Simulate one player's full game loop using wait tool."""
    turns = 0
    while turns < max_turns:
        status = await mcp.call_tool("status")
        hand, is_my_turn, game_over = parse_state(status)

        if game_over:
            print(f"[{label}] 🏁 {[l for l in status.splitlines() if 'GAME OVER' in l][0]}")
            return True

        if not is_my_turn:
            print(f"[{label}] ⏳ Calling wait tool...")
            wait_result = await mcp.call_tool("wait", {"timeout": 60})
            print(f"[{label}] 🔔 {wait_result}")
            if "GAME OVER" in wait_result or "wins" in wait_result:
                print(f"[{label}] 🏁 Game over detected via wait.")
                return True
            continue

        # It's our turn
        card_idx, chosen_color = find_playable_card(status)
        if card_idx:
            args = {"card_index": card_idx}
            if chosen_color:
                args["chosen_color"] = chosen_color
            result = await mcp.call_tool("play", args)
            print(f"[{label}] ✅ {result}")
        else:
            result = await mcp.call_tool("draw")
            print(f"[{label}] 🃏 {result}")

        turns += 1
        if "WIN" in result or "wins" in result:
            return True

    return False


async def main():
    game_id = sys.argv[1]
    print(f"\n🎮 Starting wait-based simulation for game: {game_id}\n")

    mcp_a = MCPClient(game_id, "A")
    mcp_b = MCPClient(game_id, "B")

    await mcp_a.start()
    await mcp_b.start()

    # Run both players concurrently
    results = await asyncio.gather(
        simulate_player(mcp_a, "Player A", max_turns=50),
        simulate_player(mcp_b, "Player B", max_turns=50),
    )

    await mcp_a.close()
    await mcp_b.close()

    if any(results):
        print("\n✅ Test PASSED: Game completed successfully using wait tool.")
    else:
        print("\n❌ Test FAILED: Game did not complete within turn limit.")

asyncio.run(main())
EOF

echo "🚀 Running wait-based two-player simulation..."
echo ""
$PYTHON /tmp/wait_test_runner.py "$GAME_ID"

echo ""
echo "============================================"
echo "  run_wait_test.sh complete"
echo "============================================"