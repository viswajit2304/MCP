#!/bin/bash
# llm_play.sh — Example invocation for Part 4 (LLM vs Human with Redis Pub/Sub Wait)
# Usage: bash llm_play.sh

# ── API Key (set your Anthropic API key here) ──────────────────────────────
export ANTHROPIC_API_KEY="<API_token>"

# ── Validate API key is set ────────────────────────────────────────────────
if [ -z "$ANTHROPIC_API_KEY" ]; then
    echo "❌ Error: ANTHROPIC_API_KEY is not set."
    echo "   Edit llm_play.sh and set your API key at the top."
    exit 1
fi

GAME_ID="llmgame_$(date +%s)"  # Unique game ID using timestamp

echo "============================================"
echo "  UNO MCP Game — Part 4: LLM vs Human"
echo "  Game ID: $GAME_ID"
echo "============================================"
echo ""

# Flush any old game state
redis-cli DEL "uno:game:$GAME_ID:state" > /dev/null
echo "✅ Redis state cleared."
echo ""
echo "  Terminal 1 (Human A):  python3 chat.py --game=$GAME_ID --human --player=A"
echo "  Terminal 2 (LLM B):    python3 chat.py --game=$GAME_ID"
echo ""
echo "Launching LLM Player B in background..."
ANTHROPIC_API_KEY="$ANTHROPIC_API_KEY" python3 chat.py --game="$GAME_ID" &
LLM_PID=$!

echo "LLM Player B started (PID: $LLM_PID)"
echo ""
echo "Launching Human Player A (interactive)..."
python3 chat.py --game="$GAME_ID" --human --player=A

# When human exits, kill LLM background process
echo ""
echo "Game ended. Cleaning up LLM process (PID: $LLM_PID)..."
kill $LLM_PID 2>/dev/null
echo "Done."
