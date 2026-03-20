#!/usr/bin/env python3
"""
chat.py — Part 4: LLM UNO Player with Redis Pub/Sub Wait Tool

Usage:
Terminal 1 (Human A): python3 chat.py --game=llmgame --human --player=A
Terminal 2 (LLM B):   python3 chat.py --game=llmgame
"""

import asyncio
import argparse
import os
import json
import sys
import anthropic


# ── MCP Subprocess Client ────────────────────────────────────────────────────

class MCPClient:
    def __init__(self, game_id: str, player: str):
        self.game_id = game_id
        self.player = player
        self.proc = None
        self._req_id = 0

    async def start(self):
        self.proc = await asyncio.create_subprocess_exec(
            sys.executable, "main.py",
            "--game", self.game_id,
            "--player", self.player,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        await self._handshake()

    async def _send(self, method: str, params: dict) -> dict:
        self._req_id += 1
        msg = json.dumps({
            "jsonrpc": "2.0",
            "id": self._req_id,
            "method": method,
            "params": params,
        }) + "\n"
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
            "clientInfo": {"name": "chat", "version": "1.0"},
        })
        self.proc.stdin.write(
            b'{"jsonrpc":"2.0","method":"notifications/initialized","params":{}}\n'
        )
        await self.proc.stdin.drain()

    async def call_tool(self, name: str, args: dict = None) -> str:
        resp = await self._send("tools/call", {
            "name": name,
            "arguments": args or {},
        })
        return resp["result"]["content"][0]["text"]

    async def close(self):
        if self.proc:
            self.proc.stdin.close()
            await self.proc.wait()


# ── LLM Player ───────────────────────────────────────────────────────────────

SYSTEM_PROMPT = """You are an expert UNO player. Your response must ALWAYS be valid JSON only.

CRITICAL RULES — read carefully before every move:
- A card is playable ONLY if:
    a) It is a Wild or Wild Draw Four (always playable), OR
    b) Its COLOR matches the current color shown, OR
    c) Its VALUE/TYPE matches the top card's value/type
- If NO card satisfies the above rules, you MUST respond with {"action": "draw"}.
- NEVER attempt to play a card that does not match. When in doubt, draw.
- If you played a card last turn and got an error, pick a DIFFERENT card or draw.

Response format (JSON only, no markdown):
- To play:  {"action": "play", "card_index": <number>, "chosen_color": "<​Red|Yellow|Green|Blue>"}
  (chosen_color only required for Wild cards)
- To draw:  {"action": "draw"}

Strategy tips:
- Play action cards (Skip, Reverse, Draw Two) aggressively.
- Save Wild/Wild Draw Four for when truly stuck or to win.
- When playing a Wild, choose the color you have the most cards of.
"""

def build_user_prompt(status_text: str, error_count: int, last_error: str = None) -> str:
    prompt = status_text
    if last_error:
        prompt += f"\n\n⚠️ Your last play failed: {last_error}"
        prompt += f"\nConsecutive errors: {error_count}/3"
    if error_count >= 2:
        prompt += "\n\n🚨 WARNING: You are about to be force-drawn. If you cannot find a valid card, respond with {\"action\": \"draw\"} NOW."
    prompt += "\n\nWhat is your move? Respond with JSON only."
    return prompt


async def run_llm_player(game_id: str):
    print(f"\n🤖 LLM Player B connecting to game: {game_id}\n")

    client_llm = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
    mcp = MCPClient(game_id, "B")
    await mcp.start()

    print("=== LLM Player B Ready (Part 4: Pub/Sub Wait) ===\n")

    consecutive_errors = 0
    last_error_msg = None

    while True:
        # 1. Get current status
        status_text = await mcp.call_tool("status")

        if "GAME OVER" in status_text:
            print("\n" + status_text)
            print("🏁 Game over! LLM exiting.")
            break

        # 2. If NOT our turn → call wait tool (blocks via Redis Pub/Sub)
        if "Status: YOUR TURN" not in status_text:
            print("⏳ Calling wait tool — blocking until Player A moves...")
            wait_result = await mcp.call_tool("wait", {"timeout": 120})
            print(f"🔔 {wait_result}")

            if "GAME OVER" in wait_result or "wins" in wait_result:
                print("🏁 Game over!")
                break
            continue

        # 3. Force draw if 3 consecutive errors
        if consecutive_errors >= 3:
            print(f"🔁 {consecutive_errors} consecutive errors — forcing draw!")
            result = await mcp.call_tool("draw")
            print(f"✅ Forced Draw Result: {result}")
            consecutive_errors = 0
            last_error_msg = None
            await asyncio.sleep(1)
            continue

        # 4. It IS our turn — show status and ask LLM
        print("\n--- Current Status ---")
        print(status_text)

        user_prompt = build_user_prompt(status_text, consecutive_errors, last_error_msg)

        response = client_llm.messages.create(
            model="claude-3-haiku-20240307",
            max_tokens=256,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_prompt}],
        )

        raw = response.content[0].text.strip()
        print(f"🧠 LLM Decision: {raw}")

        try:
            clean_json = raw.replace("```json", "").replace("```", "").strip()
            decision = json.loads(clean_json)
            action = decision.get("action")

            if action == "play":
                args = {"card_index": decision["card_index"]}
                if "chosen_color" in decision:
                    args["chosen_color"] = decision["chosen_color"].title()
                result = await mcp.call_tool("play", args)
                print(f"✅ Play Result: {result}")

                if result.startswith("Error:"):
                    consecutive_errors += 1
                    last_error_msg = result
                    print(f"⚠️ Error #{consecutive_errors}: {result}")
                else:
                    consecutive_errors = 0
                    last_error_msg = None

            elif action == "draw":
                result = await mcp.call_tool("draw")
                print(f"✅ Draw Result: {result}")
                consecutive_errors = 0
                last_error_msg = None

            else:
                print(f"⚠️ Unknown action '{action}' — drawing instead.")
                await mcp.call_tool("draw")
                consecutive_errors = 0
                last_error_msg = None

        except Exception as e:
            print(f"⚠️ JSON parse error: {e} — drawing instead.")
            await mcp.call_tool("draw")
            consecutive_errors = 0
            last_error_msg = None

        await asyncio.sleep(1)

    await mcp.close()


# ── Human Player ─────────────────────────────────────────────────────────────

async def run_human_player(game_id: str, player: str):
    mcp = MCPClient(game_id, player)
    await mcp.start()

    print(f"\n👤 Human Player {player} — Commands: play <n> [color] | draw | quit\n")

    while True:
        text = await mcp.call_tool("status")
        print("\n" + text + "\n")

        if "GAME OVER" in text:
            print("🏁 Game ended.")
            break

        if "YOUR TURN" not in text:
            print("⏳ Waiting for opponent (Pub/Sub)...")
            wait_result = await mcp.call_tool("wait", {"timeout": 120})
            print(f"🔔 {wait_result}")
            if "GAME OVER" in wait_result or "wins" in wait_result:
                print("🏁 Game over!")
                break
            continue

        cmd = input("Your move > ").strip().lower()

        if cmd == "quit":
            break
        elif cmd.startswith("play"):
            try:
                parts = cmd.split()
                idx = int(parts[1])
                color = parts[2].capitalize() if len(parts) > 2 else None
                args = {"card_index": idx}
                if color:
                    args["chosen_color"] = color
                print(await mcp.call_tool("play", args))
            except Exception:
                print("❌ Invalid command. Use: play <index> [color]")
        elif cmd == "draw":
            print(await mcp.call_tool("draw"))

    await mcp.close()


# ── Entry Point ───────────────────────────────────────────────────────────────

async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--game", default="llmgame", help="Unique ID for the game session")
    ap.add_argument("--human", action="store_true", help="Run as human player")
    ap.add_argument("--player", default="A", choices=["A", "B"], help="Player ID (A or B)")
    args = ap.parse_args()

    if args.human:
        await run_human_player(args.game, args.player)
    else:
        await run_llm_player(args.game)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass