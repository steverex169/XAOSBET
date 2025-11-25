from flask import Flask, render_template, request, jsonify
import json, threading, time
from scraper import launch_bot  # We'll wrap your existing bot logic in a function

app = Flask(__name__)
bot_thread = None
stop_flag_ref = {"stop": False}
CONFIG_FILE = "config.json"

# ===== Config Load/Save =====
def load_config():
    with open(CONFIG_FILE) as f:
        return json.load(f)

def save_config(config):
    with open(CONFIG_FILE, "w") as f:
        json.dump(config, f, indent=2)

# ===== Routes =====
@app.route('/')
def dashboard():
    config = load_config()
    return render_template('dashboard.html', rules=config['rules'], allowed=config['allowed_players_with_sports'])

@app.route('/start_bot', methods=['POST'])
def start_bot_route():
    global bot_thread, stop_flag_ref
    if bot_thread and bot_thread.is_alive():
        return jsonify({"status":"already_running"})
    stop_flag_ref = {"stop": False}

    def run():
        launch_bot(stop_flag_ref)

    bot_thread = threading.Thread(target=run, daemon=True)
    bot_thread.start()
    return jsonify({"status":"started"})

@app.route('/stop_bot', methods=['POST'])
def stop_bot_route():
    global stop_flag_ref
    stop_flag_ref["stop"] = True  # this tells scraper.py to exit
    return jsonify({"status":"stopping"})


@app.route('/update_config', methods=['POST'])
def update_config():
    data = request.json
    save_config(data)
    return jsonify({"status":"saved"})

if __name__ == '__main__':
    app.run(debug=True)
