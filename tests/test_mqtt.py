import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from paho.mqtt import client as mqtt

from nexa_pi_controller.mqtt import MqttBridge


class MqttBridgeTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.client.is_connected.return_value = True
        self.client.publish.return_value.rc = mqtt.MQTT_ERR_SUCCESS
        self.client.subscribe.return_value = (mqtt.MQTT_ERR_SUCCESS, 1)
        self.client.loop_start.return_value = mqtt.MQTT_ERR_SUCCESS
        with patch.object(mqtt, "Client", return_value=self.client):
            self.sync = Mock()
            self.command = Mock()
            self.bridge = MqttBridge("broker", "1883", "user", "password",
                                     self.sync, self.command)

    def test_setup_connect_and_reconnect(self):
        self.client.username_pw_set.assert_called_once_with("user", "password")
        self.client.will_set.assert_called_once_with(
            "nexa/availability", "offline", retain=True
        )
        with patch("nexa_pi_controller.mqtt.threading.Thread") as thread:
            self.bridge.start()
        self.client.connect_async.assert_called_once_with("broker", 1883)
        self.client.loop_start.assert_called_once()
        thread.return_value.start.assert_called_once()
        reason = SimpleNamespace(is_failure=False)
        self.bridge.on_connect(self.client, None, None, reason, None)
        self.bridge.on_connect(self.client, None, None, reason, None)
        self.assertEqual(self.sync.call_count, 2)
        self.assertEqual(self.client.subscribe.call_count, 2)
        self.client.subscribe.assert_called_with("nexa/+/set")
        self.client.publish.assert_called_with("nexa/availability", "online", retain=True)

    def test_discovery_state_and_removal_are_retained(self):
        self.bridge.publish_device({"unit": 4, "name": "Lamp"})
        topic, payload = self.client.publish.call_args.args
        self.assertEqual(topic, "homeassistant/switch/nexa_4/config")
        self.assertEqual(json.loads(payload), {
            "name": "Lamp",
            "unique_id": "nexa_4",
            "command_topic": "nexa/4/set",
            "state_topic": "nexa/4/state",
            "availability_topic": "nexa/availability",
            "payload_on": "ON",
            "payload_off": "OFF",
            "device": {"identifiers": ["nexa_controller"], "name": "Nexa Controller"},
        })
        self.assertTrue(self.client.publish.call_args.kwargs["retain"])
        self.client.publish.reset_mock()
        self.bridge.publish_state(4, True)
        self.bridge.publish_state(4, False)
        self.bridge.publish_state(4, None)
        self.bridge.remove_device(4)
        self.assertEqual(self.client.publish.call_args_list, [
            call("nexa/4/state", "ON", retain=True),
            call("nexa/4/state", "OFF", retain=True),
            call("nexa/4/state", "", retain=True),
            call("homeassistant/switch/nexa_4/config", "", retain=True),
            call("nexa/4/state", "", retain=True),
        ])

    def test_commands_are_validated_and_processed_once(self):
        for topic, payload in (
            ("nexa/4/set", b"ON"), ("nexa/4/set", b"OFF"),
            ("nexa/04/set", b"ON"), ("nexa/16/set", b"ON"),
            ("nexa/4/set", b"on"), ("nexa/4/state", b"ON"),
        ):
            self.bridge.on_message(None, None, SimpleNamespace(topic=topic, payload=payload))
        self.bridge.commands.put(None)
        self.bridge._work()
        self.assertEqual(self.command.call_args_list, [call(4, True), call(4, False)])

    def test_offline_changes_are_left_for_reconnect_and_stop_publishes_offline(self):
        self.client.is_connected.return_value = False
        self.bridge.publish_state(4, True)
        self.client.publish.assert_not_called()
        self.client.is_connected.return_value = True
        self.bridge.stop()
        self.client.publish.assert_called_once_with("nexa/availability", "offline", retain=True)
        self.client.disconnect.assert_called_once()
        self.client.loop_stop.assert_called_once()

    def test_failed_connection_does_not_synchronize(self):
        self.bridge.on_connect(self.client, None, None, SimpleNamespace(is_failure=True), None)
        self.sync.assert_not_called()
        self.client.publish.assert_not_called()

    def test_invalid_port_or_network_loop_failure_is_reported(self):
        with self.assertRaises(ValueError):
            MqttBridge("broker", "65536", None, None, self.sync, self.command)
        self.client.loop_start.return_value = mqtt.MQTT_ERR_INVAL
        with self.assertRaises(RuntimeError):
            self.bridge.start()


if __name__ == "__main__":
    unittest.main()
