from scout.config import ScoutSettings


# Por defecto Scout arranca en modo seguro: sin Gemini real y con vacantes offline.
def test_defaults_seguros(monkeypatch):
    for var in ("USE_REAL_GEMINI", "GEMINI_API_KEY", "SCOUT_OFFLINE", "ADZUNA_APP_ID", "ADZUNA_APP_KEY"):
        monkeypatch.delenv(var, raising=False)

    settings = ScoutSettings()

    assert settings.use_real_gemini is False
    assert settings.scout_offline is True
    assert settings.adzuna_enabled is False
    assert settings.scout_max_steps == 12


# Adzuna es opcional: se habilita solo con las dos credenciales, y la key no se expone.
def test_adzuna_requiere_credenciales_y_se_enmascara(monkeypatch):
    monkeypatch.setenv("ADZUNA_APP_ID", "abc")
    monkeypatch.setenv("ADZUNA_APP_KEY", "secreto-123")

    settings = ScoutSettings()

    assert settings.adzuna_enabled is True
    assert settings.safe_dict()["adzuna_app_key"] == "***configurada***"
    assert "secreto-123" not in str(settings.safe_dict())


# Routing de modelo (C4): el CV usa su propio modelo solo si se configura.
def test_modelo_cv(monkeypatch):
    from scout.config import ScoutSettings
    from scout.llm.providers import build_provider

    assert ScoutSettings(default_model="liviano").modelo_cv == "liviano"
    assert ScoutSettings(default_model="liviano", cv_model="").modelo_cv == "liviano"
    settings = ScoutSettings(default_model="liviano", cv_model="fuerte")
    assert settings.modelo_cv == "fuerte"
    assert build_provider(settings, model=settings.modelo_cv).model == "fake:fuerte"
