# UNO MCP Game — Solution Documentation

## Overview

This project implements a **distributed 2-player UNO game** using the **Model Context Protocol (MCP)** and **Redis** for shared state. An LLM (Claude) acts as one player, while a human plays interactively via the terminal.

The key challenge was that MCP servers are stateless by design, but UNO requires shared, persistent state across two separate processes. The solution uses **Redis as the single source of truth** and **Redis Pub/Sub** for real-time turn synchronization.

---

## Repository Structure

```
project_mcp_game/
├── main.py          # MCP server — UNO game logic + Redis state + tools
├── chat.py          # MCP client — Human CLI player + LLM player (Claude)
├── test.py          # Automated integration test — simulates a full game
├── run_test.sh      # Shell script to run the automated test
├── run_wait.sh      # Shell script to debug the wait/Pub/Sub mechanism
├── llm_play.sh      # Shell script to launch Human vs LLM game
└── solution.md      # This file
```

---

## Architecture

```
┌─────────────────────┐        stdio JSON-RPC        ┌─────────────────────┐
│   chat.py           │ ◄──────────────────────────► │   main.py           │
│   (Player A: Human) │                               │   (MCP Server)      │
└─────────────────────┘                               │                     │
                                                      │  Tools:             │
┌─────────────────────┐        stdio JSON-RPC        │  - status           │
│   chat.py           │ ◄──────────────────────────► │  - play             │
│   (Player B: LLM)   │                               │  - draw             │
└─────────────────────┘                               │  - wait (Pub/Sub)   │
                                                      └────────┬────────────┘
                                                               │
                                                      ┌────────▼────────────┐
                                                      │       Redis         │
                                                      │  uno:game:{id}:state│
                                                      │  uno:game:{id}:chan  │
                                                      └─────────────────────┘
```

Each player runs a **separate instance** of `main.py` as a subprocess. Both instances share state through Redis. The `wait` tool uses **Redis Pub/Sub** to block until the opponent makes a move.

---

## Implementation

### `main.py` — MCP Server

**Responsibilities:**
- Full UNO game logic (deck building, card validation, action effects)
- Redis state management (load/save game state as JSON)
- MCP tool definitions and handlers

**Redis State Schema:**
```json
{
  "deck": [...],
  "discard": [...],
  "hands": { "A": [...], "B": [...] },
  "current_player": "A",
  "current_color": "Red",
  "direction": 1,
  "last_move": 1234567890.123
}
```

**MCP Tools:**

| Tool | Input | Description |
|------|-------|-------------|
| `status` | none | Returns hand, top card, color, draw pile size, opponent card count, and turn status |
| `play` | `card_index`, optional `chosen_color` | Validates and plays a card; applies action effects |
| `draw` | none | Draws a card from the deck; passes turn |
| `wait` | `timeout` (seconds) | Blocks via Redis Pub/Sub until it is this player's turn |

**Card Rules Implemented:**
- Number cards: match by color or value
- Skip: opponent loses their turn
- Reverse: in 2-player mode, acts as Skip
- Draw Two: opponent draws 2 and is skipped
- Wild: player chooses new color
- Wild Draw Four: opponent draws 4, is skipped, player chooses color

**Argument Parsing:**
```bash
python3 main.py --game <game_id> --player <A|B>
```

Player A initializes the game if no Redis state exists. Player B joins the existing game.

---

### `chat.py` — MCP Client

**Responsibilities:**
- Spawn `main.py` as a subprocess
- Speak MCP JSON-RPC over stdio (handshake + tool calls)
- Provide a human CLI interface
- Drive an LLM (Claude) as an autonomous player

**`MCPClient` class:**
- Manages subprocess lifecycle
- Handles MCP `initialize` / `notifications/initialized` handshake
- Sends `tools/call` requests and reads matched responses by `id`

**Human Player Mode (`--human`):**
```
Commands: play <n> [color] | draw | quit
```
- Calls `status` each loop iteration
- Calls `wait` when it is not the human's turn (blocks via Pub/Sub)
- Accepts and executes commands from stdin

**LLM Player Mode (default):**
- Uses `anthropic.Anthropic` with `claude-3-haiku-20240307`
- Loop:
  1. Call `status`
  2. If not LLM's turn → call `wait` (blocks)
  3. Build prompt with current status + error context
  4. Ask Claude for a JSON decision: `{"action": "play", "card_index": N}` or `{"action": "draw"}`
  5. Execute the decision via MCP tool call
  6. Track consecutive errors; force `draw` after 3 failures

**Infinite Loop Prevention:**
- Error counter tracks consecutive failed `play` attempts
- After 3 errors, the client force-calls `draw` and resets the counter
- The prompt is enriched with the last error message and a warning to help the LLM self-correct

---

### `test.py` — Automated Integration Test

**Responsibilities:**
- Spin up two `main.py` subprocesses (Player A and B)
- Simulate a full game programmatically
- Assert correct behavior throughout

**Approach:**
- Uses `asyncio` for concurrent subprocess management
- Parses `status` output to extract hand contents and turn state
- Finds playable cards using the same matching rules as the server
- Plays cards or draws as needed until one player wins or a max turn limit is reached

**What it verifies:**
- MCP protocol handshake works correctly
- `status`, `play`, and `draw` tools function as expected
- Redis state is shared correctly between two separate processes
- Turn alternation is enforced
- Action cards (Skip, Draw Two, Wild Draw Four) apply correctly
- Game terminates with a winner

---

## Shell Scripts

### `run_test.sh`
Runs the automated integration test:
```bash
#!/bin/bash
source venv/bin/activate
redis-cli del uno:game:testgame:state > /dev/null
python3 test.py
```

### `run_wait.sh`
Debugs the `wait` / Pub/Sub mechanism in isolation:
```bash
#!/bin/bash
source venv/bin/activate
GAME=waitdebug
redis-cli del uno:game:$GAME:state > /dev/null
echo "Starting Player A..."
python3 main.py --game $GAME --player A &
sleep 1
echo "Starting Player B (will call wait)..."
python3 main.py --game $GAME --player B
```

### `llm_play.sh`
Launches a full Human vs LLM game:
```bash
#!/bin/bash
source venv/bin/activate
GAME_ID="llmgame_$(date +%s)"
redis-cli del uno:game:$GAME_ID:state > /dev/null
echo "Terminal 1 (Human A):  python3 chat.py --game=$GAME_ID --human --player=A"
echo "Terminal 2 (LLM B):    python3 chat.py --game=$GAME_ID"
python3 chat.py --game=$GAME_ID &
python3 chat.py --game=$GAME_ID --human --player=A
```

---

## Environment Setup

```bash
# 1. Verify Python version (3.11+ required)
python3 --version

# 2. Create and activate virtual environment
python3 -m venv venv
source venv/bin/activate

# 3. Install dependencies
pip install -e .
pip install mcp redis anthropic

# 4. Start Redis
brew services start redis      # macOS
# or
redis-server                   # Linux / manual

# 5. Set API key
export ANTHROPIC_API_KEY=your_key_here
```

---

## Running the Project

### Automated Test
```bash
bash run_test.sh
```

### Human vs LLM (two terminals)
```bash
# Terminal 1 — Human Player A
source venv/bin/activate
python3 chat.py --game=mygame --human --player=A

# Terminal 2 — LLM Player B
source venv/bin/activate
export ANTHROPIC_API_KEY=your_key_here
python3 chat.py --game=mygame
```

### Or use the launcher script
```bash
bash llm_play.sh
```

---

## Sample Logs

### Automated Test Output
```
[Round 1] Player A plays: Yellow Draw Two → Opponent draws 2, skipped
[Round 2] Player A plays: Yellow 9
[Round 3] Player B plays: Red 9
...
✅ Test completed: Player A wins after 13 rounds.
```

### Human vs LLM Session
```
👤 Human Player A — Commands: play <n> [color] | draw | quit

=== Your Hand ===
 1. Blue Reverse
 2. Yellow Draw Two
 3. Yellow 9
 ...
Top card: Yellow 1 | Color: Yellow
Status: YOUR TURN

Your move > play 2
You played 'Yellow Draw Two'. Opponent draws 2 cards and is skipped! Cards remaining: 6.
```

```
🤖 LLM Player B connecting to game: llmgame_1772040253
⏳ Calling wait tool — blocking until Player A moves...
🔔 It is now your turn! Top card: Yellow Draw Two, Color: Yellow

--- Current Status ---
Status: YOUR TURN
🧠 LLM Decision: {"action": "play", "card_index": 7, "chosen_color": "Yellow"}
✅ Play Result: You played 'Yellow 7'. Cards remaining: 7.
```

### LLM Error Recovery Log
```
🧠 LLM Decision: {"action": "play", "card_index": 4, "chosen_color": "Red"}
✅ Play Result: Error: Cannot play 'Red 4' on 'Yellow 3' (current color: Yellow).
⚠️ Error #1

🧠 LLM Decision: {"action": "play", "card_index": 1}
✅ Play Result: Error: Cannot play 'Blue Skip' on 'Yellow 3' (current color: Yellow).
⚠️ Error #2

🧠 LLM Decision: {"action": "play", "card_index": 4}
✅ Play Result: Error: Cannot play 'Red 4' on 'Yellow 3' (current color: Yellow).
⚠️ Error #3

🔁 3 consecutive errors — forcing draw!
✅ Forced Draw Result: You drew: 'Wild'. Turn passes to Player A.
```

---

## Incremental Development Progress

| Phase | What was built | Key outcome |
|-------|---------------|-------------|
| 1 | UNO logic + Redis state + MCP skeleton in `main.py` | Raw JSON-RPC calls via `echo` worked |
| 2 | Fixed MCP handler signatures (`handle_command`, `list_tools`) | `status` tool returned correct hand |
| 3 | `test.py` — automated 2-player game simulation | Full game played to completion, Player A won |
| 4 | `chat.py` — `MCPClient`, human CLI, basic LLM loop | Human and LLM could play interactively |
| 5 | `wait` tool with Redis Pub/Sub in `main.py` + `chat.py` | LLM blocks correctly until opponent moves |
| 6 | Infinite loop fix — error counter + forced draw | LLM no longer hangs when it has no valid card |

---

## Key Design Decisions

- **Redis as shared state:** Allows two completely separate Python processes to share game state without any direct IPC.
- **Pub/Sub for `wait`:** Instead of polling, the `wait` tool subscribes to a Redis channel and blocks until a message is published after each move. This is efficient and avoids busy-waiting.
- **Server-side rule enforcement:** The MCP server (`main.py`) validates every move. The LLM cannot cheat or make illegal plays — the server rejects them with an error message.
- **LLM safety net:** The 3-strike forced-draw rule ensures the game always progresses even when the LLM makes repeated mistakes, without requiring any changes to the server.
- **JSON-only LLM responses:** The system prompt constrains Claude to respond with structured JSON only, making parsing reliable and avoiding free-text ambiguity.
