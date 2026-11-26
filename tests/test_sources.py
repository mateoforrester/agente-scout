import httpx

from scout.schemas import WORLDWIDE
from scout.sources.base import detectar_idioma, html_a_texto, pais_a_iso, paises_a_iso, sueldo_mensual
from scout.sources.fixture import FixtureSource
from scout.sources.getonboard import GetOnBoardSource
from scout.sources.himalayas import HimalayasSource

# Respuestas con la misma forma que devolvieron las APIs reales, con datos ficticios.
GOB_PAYLOAD = {
    "data": [
        {
            "id": "backend-python-andes",
            "type": "job",
            "attributes": {
                "title": "Desarrollador/a Backend Python",
                "description": "<p>Buscamos <strong>backend</strong> con Python y FastAPI.</p>",
                "functions": "<ul><li>Diseñar APIs</li></ul>",
                "remote_modality": "remote_local",
                "countries": ["Argentina", "Chile"],
                "min_salary": 2500,
                "max_salary": 3200,
                "lang": "es",
                "published_at": 1793133968,
                "seniority": {"data": {"id": 3, "type": "seniority"}},
                "company": {"data": {"id": "andes", "attributes": {"name": "Andes Labs"}}},
            },
            "links": {"public_url": "https://www.getonbrd.com/jobs/backend-python-andes"},
        },
        {
            "id": "sin-titulo",
            "type": "job",
            "attributes": {"description": "roto"},
        },
    ],
    "meta": {"page": 1, "per_page": 2, "total_pages": 1},
}

HIM_PAYLOAD = {
    "jobs": [
        {
            "guid": "https://himalayas.app/companies/nimbus/jobs/api-dev",
            "title": "API Developer",
            "companyName": "Nimbus Tech",
            "description": "<p>We are looking for a developer with experience in Python. You will work with our team.</p>",
            "locationRestrictions": [],
            "minSalary": 60000,
            "maxSalary": 84000,
            "currency": "usd",
            "salaryPeriod": "annual",
            "seniority": ["Mid-level"],
            "pubDate": 1793193750,
            "applicationLink": "https://himalayas.app/companies/nimbus/jobs/api-dev?utm_source=api",
        }
    ]
}


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


# Get on Board: se normaliza empresa, modalidad, países, seniority y sueldo en USD;
# un ítem roto no tira abajo al resto: el resultado queda "partial".
def test_getonboard_normaliza_y_marca_parcial():
    source = GetOnBoardSource(_client(lambda request: httpx.Response(200, json=GOB_PAYLOAD)))

    resultado = source.buscar("python backend")

    assert resultado.ok and resultado.status == "partial" and resultado.descartadas == 1
    vacante = resultado.vacantes[0]
    assert vacante.id == "getonboard:backend-python-andes"
    assert vacante.empresa == "Andes Labs"
    assert vacante.modalidad == "remoto"
    assert vacante.paises_elegibles == ["AR", "CL"]
    assert vacante.seniority == "semi_senior"
    assert (vacante.sueldo_min, vacante.moneda) == (2500, "USD")
    assert "Diseñar APIs" in vacante.descripcion and "<" not in vacante.descripcion


# Himalayas: sueldo anual → mensual, sin restricción de país = cualquier país.
def test_himalayas_normaliza_sueldo_y_paises():
    source = HimalayasSource(_client(lambda request: httpx.Response(200, json=HIM_PAYLOAD)), pais="AR")

    resultado = source.buscar("python")

    vacante = resultado.vacantes[0]
    assert resultado.status == "success"
    assert vacante.sueldo_min == 5000 and vacante.sueldo_max == 7000
    assert vacante.moneda == "USD"
    assert vacante.paises_elegibles == [WORLDWIDE]
    assert vacante.seniority == "semi_senior"
    assert vacante.idioma == "en"


# Himalayas recibe el país del usuario para filtrar vacantes elegibles desde ahí.
def test_himalayas_envia_pais_del_usuario():
    vistos = {}

    def handler(request):
        vistos.update(request.url.params)
        return httpx.Response(200, json={"jobs": []})

    HimalayasSource(_client(handler), pais="AR").buscar("python")

    assert vistos["country"] == "AR"


# Error ≠ falta de información: fuente caída, límite de uso y respuesta rara
# devuelven failed con un error_code, nunca "cero vacantes" como si estuviera todo bien.
def test_fallas_de_fuente_tienen_error_code():
    def timeout(request):
        raise httpx.ReadTimeout("lento", request=request)

    casos = {
        "timeout": timeout,
        "rate_limited": lambda request: httpx.Response(429),
        "http_error": lambda request: httpx.Response(503),
        "invalid_schema": lambda request: httpx.Response(200, json={"otra_cosa": []}),
        "unavailable": lambda request: httpx.Response(200, text="<html>no es json</html>"),
    }
    for esperado, handler in casos.items():
        resultado = GetOnBoardSource(_client(handler)).buscar("python")
        assert (resultado.ok, resultado.status, resultado.error_code) == (False, "failed", esperado)


# Cero resultados con la fuente funcionando es "success": ahí sí no hay vacantes.
def test_cero_resultados_no_es_error():
    resultado = HimalayasSource(_client(lambda request: httpx.Response(200, json={"jobs": []}))).buscar("cobol")
    assert resultado.ok and resultado.status == "success" and resultado.vacantes == []


# Países en inglés o español se llevan a ISO; "Remote" significa cualquier país.
def test_normalizacion_de_paises():
    assert pais_a_iso("Argentina") == "AR"
    assert pais_a_iso("México") == "MX"
    assert pais_a_iso("Brasil") == "BR"
    assert pais_a_iso("Falkland Islands (Malvinas)") == "FK"
    assert pais_a_iso("Remote") == WORLDWIDE
    assert pais_a_iso("Narnia") is None
    assert paises_a_iso(["Remote", "Chile"]) == [WORLDWIDE]
    assert paises_a_iso(None) is None


# Todos los sueldos se comparan en su equivalente mensual.
def test_sueldo_mensual():
    assert sueldo_mensual(120000, "annual") == 10000
    assert sueldo_mensual(25, "hourly") == 4000
    assert sueldo_mensual(3000, "monthly") == 3000
    assert sueldo_mensual(3000, "desconocido") is None
    assert sueldo_mensual(None, "annual") is None


# Helpers de texto: HTML a texto plano y detección liviana de idioma.
def test_helpers_de_texto():
    assert html_a_texto("<p>Hola&nbsp;<b>mundo</b></p><br>chau") == "Hola mundo\nchau"
    assert detectar_idioma("Buscamos una persona con experiencia en Python para el equipo") == "es"
    assert detectar_idioma("We are looking for a developer with experience and you will") == "en"
    assert detectar_idioma("Python FastAPI") is None


# Una página completa trae CSS y JavaScript antes del aviso: si quedaran en el texto, el
# recorte que se le pasa al modelo tendría solo código y nunca llegaría al aviso.
def test_html_a_texto_descarta_estilos_y_scripts():
    pagina = (
        "<html><head><title>Analista</title><style>:root{--azul:#00f} body{margin:0}</style>"
        "<script>window.dataLayer=[];</script></head><body><noscript>activá JS</noscript>"
        "<svg><path d='M0 0'/></svg><p>Sueldo: $2.500.000</p></body></html>"
    )
    texto = html_a_texto(pagina)
    assert "Sueldo: $2.500.000" in texto
    assert "--azul" not in texto and "dataLayer" not in texto and "activá JS" not in texto


# El fixture offline filtra por palabras y puede simular una fuente caída (red team).
def test_fixture_source():
    resultado = FixtureSource().buscar("python")
    assert resultado.ok and len(resultado.vacantes) >= 5
    assert all(v.fuente == "fixture" for v in resultado.vacantes)

    caida = FixtureSource(falla="timeout").buscar("python")
    assert (caida.ok, caida.error_code) == (False, "timeout")
