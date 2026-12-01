"""Optional MQTT bridge for Home Assistant switch discovery."""

import json
import logging
import queue
import threading

logger = logging.getLogger(__name__)


class MqttBridge:
    def __init__(self, host, port, username, password, sync, command):
        from paho.mqtt import client as mqtt

        self.mqtt = mqtt
        self.host = host
        self.port = int(port)
        if not 1 <= self.port <= 65535:
            raise ValueError("MQTT_PORT must be between 1 and 65535")
        self.sync = sync
        self.command = command
        self.commands = queue.Queue()
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self.client.enable_logger(logger)
        if username:
            self.client.username_pw_set(username, password)
        self.client.will_set("nexa/availability", "offline", retain=True)
        self.client.on_connect = self.on_connect
        self.client.on_message = self.on_message
        self.client.on_disconnect = self.on_disconnect
        self.client.on_connect_fail = self.on_connect_fail

    def start(self):
        self.client.connect_async(self.host, self.port)
        result = self.client.loop_start()
        if result != self.mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"Could not start MQTT network loop: {result}")
        try:
            threading.Thread(target=self._work, name="nexa-mqtt-commands", daemon=True).start()
        except Exception:
            self.client.disconnect()
            self.client.loop_stop()
            raise

    def stop(self):
        self.commands.put(None)
        if self.client.is_connected():
            try:
                result = self.client.publish("nexa/availability", "offline", retain=True)
                result.wait_for_publish(timeout=2)
            except Exception:
                logger.exception("Could not publish MQTT shutdown availability")
        try:
            self.client.disconnect()
        finally:
            self.client.loop_stop()

    def publish(self, topic, payload):
        if not self.client.is_connected():
            return
        result = self.client.publish(topic, payload, retain=True)
        if result.rc != self.mqtt.MQTT_ERR_SUCCESS:
            logger.warning("MQTT publish failed for %s: %s", topic, result.rc)

    def publish_device(self, device):
        unit = device["unit"]
        discovery = {
            "name": device["name"],
            "unique_id": f"nexa_{unit}",
            "command_topic": f"nexa/{unit}/set",
            "state_topic": f"nexa/{unit}/state",
            "availability_topic": "nexa/availability",
            "payload_on": "ON",
            "payload_off": "OFF",
            "device": {"identifiers": ["nexa_controller"], "name": "Nexa Controller"},
        }
        self.publish(f"homeassistant/switch/nexa_{unit}/config", json.dumps(discovery))

    def remove_device(self, unit):
        self.publish(f"homeassistant/switch/nexa_{unit}/config", "")
        self.publish(f"nexa/{unit}/state", "")

    def publish_state(self, unit, on):
        self.publish(f"nexa/{unit}/state", "" if on is None else "ON" if on else "OFF")

    def on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            logger.warning("MQTT connection rejected: %s", reason_code)
            return
        try:
            result, _ = client.subscribe("nexa/+/set")
            if result != self.mqtt.MQTT_ERR_SUCCESS:
                logger.warning("MQTT subscription failed: %s", result)
            self.sync(self)
            self.publish("nexa/availability", "online")
        except Exception:
            logger.exception("Could not synchronize MQTT discovery and state")

    def on_disconnect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            logger.warning("MQTT disconnected: %s", reason_code)

    def on_connect_fail(self, client, userdata):
        logger.warning("MQTT connection failed; retrying")

    def on_message(self, client, userdata, message):
        parts = message.topic.split("/")
        if (len(parts) != 3 or parts[0] != "nexa" or parts[2] != "set"
                or parts[1] not in {str(unit) for unit in range(16)}
                or message.payload not in (b"ON", b"OFF")):
            logger.warning("Ignoring invalid MQTT command on %s", message.topic)
            return
        self.commands.put((int(parts[1]), message.payload == b"ON"))

    def _work(self):
        while True:
            command = self.commands.get()
            if command is None:
                return
            try:
                self.command(*command)
            except Exception:
                logger.exception("MQTT outlet command failed")
