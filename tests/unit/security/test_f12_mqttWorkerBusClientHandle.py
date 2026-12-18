# -*- coding: utf-8 -*-
"""Agent F-12：MqttWorkerBus 惰性创建的客户端必须写回 self._client 且 close 能停止/断开。"""
from __future__ import annotations

import sys
import types

from neurova.agent.supervisor.bus import MqttWorkerBus


class _FakePahoClient:
    instances = []

    def __init__(self):
        _FakePahoClient.instances.append(self)
        self.connected = []
        self.loopStarted = 0
        self.loopStopped = 0
        self.disconnected = 0

    def username_pw_set(self, username, password=None):
        self.credentials = (username, password)

    def connect(self, host, port, keepalive=30):
        self.connected.append((host, port, keepalive))

    def loop_start(self):
        self.loopStarted += 1

    def loop_stop(self):
        self.loopStopped += 1

    def disconnect(self):
        self.disconnected += 1


def _installFakePaho(monkeypatch):
    _FakePahoClient.instances = []
    paho = types.ModuleType("paho")
    mqtt = types.ModuleType("paho.mqtt")
    clientModule = types.ModuleType("paho.mqtt.client")
    clientModule.Client = _FakePahoClient
    mqtt.client = clientModule
    paho.mqtt = mqtt
    monkeypatch.setitem(sys.modules, "paho", paho)
    monkeypatch.setitem(sys.modules, "paho.mqtt", mqtt)
    monkeypatch.setitem(sys.modules, "paho.mqtt.client", clientModule)


def testEnsureClientStoresAndReusesSingleConnection(monkeypatch):
    _installFakePaho(monkeypatch)
    bus = MqttWorkerBus(host="broker.local", port=1884)

    first = bus._ensureClient()
    second = bus._ensureClient()

    assert bus._client is first, "惰性创建的客户端未写回 self._client"
    assert second is first, "重复调用泄漏多个 MQTT 客户端连接"
    assert len(_FakePahoClient.instances) == 1
    assert first.loopStarted == 1


def testCloseStopsAndDisconnectsOwnedClient(monkeypatch):
    _installFakePaho(monkeypatch)
    bus = MqttWorkerBus()
    client = bus._ensureClient()

    bus.close()

    assert client.loopStopped == 1, "close 未停止 loop（句柄泄漏）"
    assert client.disconnected == 1, "close 未断开 MQTT 连接"
    assert bus._client is None
