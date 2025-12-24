# Discord Game Analytics & Prediction Bot

A Python-based Discord bot that manages competitive 1v1 matches, tracks player statistics, calculates Elo rankings, and generates probability-based match outcome predictions.

## Features
- Slash-command driven match management
- Persistent player statistics using JSON storage
- Elo ranking system with dynamic K-factor
- Probability-based match predictions
- Leaderboards and detailed player stats
- Asynchronous architecture using `discord.py`

## Technologies
- Python
- discord.py
- AsyncIO
- JSON-based persistence

## AI & Analytics Concepts
- Statistical ranking systems (Elo)
- Probability-based outcome prediction
- Data-driven performance metrics
- Rule-based decision logic

## Setup
1. Clone the repository
2. Create a virtual environment
3. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
4. Create a `.env` file using `.env.example` and add your Discord token
5. Run:
   ```bash
   python bot.py
   ```

## Notes
- Tokens and production data are excluded for security and privacy.
- Commit `data/sample_db.json` only; keep `data/db.json` local.
