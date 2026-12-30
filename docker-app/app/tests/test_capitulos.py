"""Casos sacados de transcripciones reales (con sus errores)."""
from app.capitulos import anuncio, elegir, huecos


def test_anuncio():
    assert anuncio("Capítulo 7. Cuando todos los iniciados")[:2] == ("capitulo", 7)
    assert anuncio("Capítulo treinta y dos. Observo")[:2] == ("capitulo", 32)
    assert anuncio("2. Tu hijo es como un árbol. Si logras") == ("numero", 2, "2. Tu hijo es como un árbol")
    assert anuncio("Diez. Empatía. Podría darse") == ("numero", 10, "10. Empatía")
    assert anuncio("Diezocho. Algo")[:2] == ("numero", 18)
    assert anuncio("Agradecimientos. Gracias, Señor")[2] == "Agradecimientos"
    # narración normal que empieza por un número o por «parte»
    assert anuncio("Tres soldados de Osadía me persiguen") is None
    assert anuncio("Dos días después, vuelvo") is None
    assert anuncio("Parte de los soldados se va") is None
    assert anuncio("") is None


def _libro(n, falta=(), silencio=3.7):
    o = [(0.3, 0.0, "Penguin Random House presenta")]
    for i in range(1, n + 1):
        o.append((i * 1000.0, silencio, "Me arrastro por el colchón" if i in falta else f"Capítulo {i}. Texto"))
        o.append((i * 1000.0 + 400, 2.4, "¿Qué? —preguntó. ¿Estás bien?"))
    return o


def test_rellena_el_que_no_se_oyo():
    r = elegir(_libro(20, falta=(12,)), 22000)
    assert len(r) == 21 and r[0] == (0.0, "Inicio") and r[12] == (12000.0, "Capítulo 12")


def test_no_inventa():
    assert elegir([(i * 500.0, 2.0, "Y entonces se marchó") for i in range(40)], 20000) == []
    assert elegir([(100.0, 3.0, "Capítulo 1. A"), (900.0, 3.0, "Capítulo 9. B"), (5000.0, 3.0, "Capítulo 30. C")], 9000) == []


def test_numeros_con_titulo_y_partes():
    r = elegir([(28.0, 3.4, "Agradecimientos. Quiero agradecer"), (1200.0, 4.2, "Parte 1. Fundamentos. 1. Principios básicos."),
                (1380.0, 4.1, "2. Tu hijo es como un árbol. Si"), (2030.0, 4.1, "3. Disfruta el momento. La"),
                (2730.0, 4.1, "4. El ABC del cerebro para padres. La"), (4330.0, 4.2, "Parte 2. Herramientas. Seis. Apoyar. El"),
                (3670.0, 4.2, "5. Equilibrio. Una"), (6000.0, 3.0, "2. Otra cosa. Que")], 9000)
    assert [x for _, x in r] == ["Inicio", "Agradecimientos", "1. Principios básicos", "2. Tu hijo es como un árbol",
                                 "3. Disfruta el momento", "4. El ABC del cerebro para padres", "5. Equilibrio", "6. Apoyar"]


def test_huecos():
    assert huecos([(0.0, "Inicio"), (10.0, "Capítulo 1"), (50.0, "4. Empatía"), (90.0, "Capítulo 5"), (95.0, "Epílogo")]) == [(10.0, 50.0)]
