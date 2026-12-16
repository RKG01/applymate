#!/usr/bin/env bash
# ApplyMate startup script
# Usage: ./start.sh

set -e

cd "$(dirname "$0")"

# Check venv exists
if [ ! -d ".venv" ]; then
  echo "ERROR: .venv not found. Run: python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'"
  exit 1
fi

# Check .env exists
if [ ! -f ".env" ]; then
  echo "ERROR: .env not found. Copy .env.example to .env and fill in your keys."
  exit 1
fi

echo ""
echo "================================================"
echo "  ApplyMate — AI Placement Assistant"
echo "================================================"
echo ""

# Kill any previous instances on these ports
echo ">> Cleaning up old processes on ports 8000 and 8501..."
fuser -k 8000/tcp 2>/dev/null || true
fuser -k 8501/tcp 2>/dev/null || true
sleep 1

# Start the API server
echo ">> Starting API server on http://localhost:8000 ..."
.venv/bin/uvicorn applymate.main:app --host 0.0.0.0 --port 8000 > /tmp/applymate_api.log 2>&1 &
API_PID=$!

# Wait for API to be ready
echo ">> Waiting for API to be ready..."
for i in $(seq 1 15); do
  if curl -s http://localhost:8000/health > /dev/null 2>&1; then
    echo ">> API is up!"
    break
  fi
  sleep 1
done

# Start the dashboard
echo ">> Starting dashboard on http://localhost:8501 ..."
.venv/bin/streamlit run dashboard/app.py \
  --server.port 8501 \
  --server.headless true \
  --browser.gatherUsageStats false \
  > /tmp/applymate_dashboard.log 2>&1 &
DASH_PID=$!

sleep 3

echo ""
echo "================================================"
echo "  Everything is running!"
echo ""
echo "  Dashboard:  http://localhost:8501"
echo "  API docs:   http://localhost:8000/docs"
echo "  Health:     http://localhost:8000/health"
echo ""
echo "  API log:    /tmp/applymate_api.log"
echo "  Dash log:   /tmp/applymate_dashboard.log"
echo ""
echo "  Press Ctrl+C to stop everything."
echo "================================================"
echo ""

# Wait and clean up on exit
trap "echo ''; echo 'Stopping...'; kill $API_PID $DASH_PID 2>/dev/null; exit 0" INT TERM
wait
