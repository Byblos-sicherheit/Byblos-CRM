"""Gemeinsame Test-Einstellungen: Tests gehen nie ins Internet.

Ohne das schickt z. B. das Anlegen eines Kunden dessen Adresse an OpenStreetMap
(crm_stage1.geocode). Tests sollen offline gleich laufen und keine Daten nach außen geben.
"""
import urllib.request

import pytest


@pytest.fixture(autouse=True)
def no_internet(monkeypatch):
    def blocked(*args, **kwargs):
        raise OSError("Tests dürfen nicht ins Internet (conftest.py)")

    monkeypatch.setattr(urllib.request, "urlopen", blocked)
