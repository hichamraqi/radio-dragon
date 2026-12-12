"""ويندوز مزيّف: مستوى كل جهاز محفوظ في ملف، فيبقى بين عمليتين."""
import json
import os

DEVICES = [
    {"id": "dev-vm", "name": "Voicemeeter Input"},
    {"id": "dev-spk", "name": "Realtek Speakers"},
]


def _path():
    return os.environ["PROOF_WINDOWS_STATE"]


def _load():
    try:
        with open(_path(), encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


class Endpoint:
    def __init__(self, ident):
        self.ident = ident

    def GetMasterVolumeLevelScalar(self):
        return float(_load().get(self.ident, 0.5))

    def SetMasterVolumeLevelScalar(self, value, ctx):
        data = _load()
        data[self.ident] = float(value)
        with open(_path(), "w", encoding="utf-8") as fh:
            json.dump(data, fh)

    def GetMute(self):
        return False

    def SetMute(self, flag, ctx):
        return None


class Device:
    def __init__(self, spec):
        self.id = spec["id"]
        self.FriendlyName = spec["name"]
        self.state = 1

    @property
    def EndpointVolume(self):
        return Endpoint(self.id)


class AudioUtilities:
    @staticmethod
    def GetAllDevices(data_flow=None):
        return [Device(spec) for spec in DEVICES]
