"""Application configuration and hardware/data paths."""

import os

from dotenv import load_dotenv

load_dotenv()

CHIP = int(os.getenv("GPIO_CHIP", "15"))
PIN = int(os.getenv("TX_PIN", "17"))
TX_ID = int(os.getenv("TX_ID", "12345678"))
T = float(os.getenv("T", "260e-6"))
REPEAT = int(os.getenv("REPEAT", "6"))
GPIO_MODE = os.getenv("GPIO_MODE", "hardware").lower()
RX_PIN = int(os.getenv("RX_PIN", "27"))
SECRET_KEY = os.getenv("SECRET_KEY")
AUTH_USERNAME = os.getenv("AUTH_USERNAME", "admin")
AUTH_PASSWORD = os.getenv("AUTH_PASSWORD")
API_KEY = os.getenv("API_KEY")
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "false").lower() == "true"
SESSION_LIFETIME_DAYS = float(os.getenv("SESSION_LIFETIME_DAYS", 7))
PORT = int(os.getenv("PORT", 8080))
HOST = os.getenv("HOST", "127.0.0.1")
MQTT_ENABLED = os.getenv("MQTT_ENABLED", "false").lower() == "true"
MQTT_HOST = os.getenv("MQTT_HOST", "localhost")
MQTT_PORT = os.getenv("MQTT_PORT", "1883")
MQTT_USER = os.getenv("MQTT_USER")
MQTT_PASSWORD = os.getenv("MQTT_PASSWORD")

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.getenv("DATA_DIR", os.path.join(PROJECT_DIR, "data"))
STATE_FILE = os.path.join(DATA_DIR, "nexa_state.json")
DEVICES_FILE = os.path.join(DATA_DIR, "nexa_devices.json")
TIMER_FILE = os.path.join(DATA_DIR, "nexa_timers.json")
ROOMS_FILE = os.path.join(DATA_DIR, "nexa_rooms.json")
USERS_FILE = os.path.join(DATA_DIR, "nexa_users.sqlite3")
