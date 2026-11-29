"""Tasas de cambio y costos de vida/visa de referencia · SB-05.

Sebastián (diagnóstico del 23-11): *"Presupuesto en pesos y costo total
(matrícula + vida + visa), no solo en USD. Una familia colombiana piensa en
pesos y cuotas."*

## Por qué una tabla escrita a mano y no una API de tasas

El producto no llama servicios externos en caliente para esto, a propósito:

* una API caída o lenta no puede tumbar el catálogo;
* una cifra que cambia cada vez que la familia recarga la página genera más
  desconfianza que una que dice de qué mes es;
* estas cifras son para **orientar** ("¿esto es de 40 o de 140 millones?"), no
  para pagar. La diferencia entre la tasa del día y la de hace un mes no cambia
  esa decisión; inventar precisión sí la cambia.

Todo lo que se muestra a partir de aquí va marcado como **aproximado** y con la
fecha de `ACTUALIZADO`. Para actualizar: cambia las cifras, cambia la fecha y
corre `tests/test_costos_referencia.py`.

## Qué es el "costo de vida" de esta tabla

Para cada país es **lo que el propio gobierno exige demostrar para la visa de
estudiante** (Canadá, Australia, Reino Unido, Alemania, Francia, España,
Irlanda, Nueva Zelanda). Se eligió esa cifra y no un promedio de blogs porque es
oficial, se puede citar y es la que la familia va a tener que demostrar igual.
Es un **piso**: en ciudades grandes la vida suele costar más. Estados Unidos no
publica un mínimo; ahí va una estimación redondeada del costo de vida fuera del
campus que publican las propias universidades.

Un país que no está aquí (Italia, Malta, Emiratos…) **no muestra total**: es
mejor no dar el número que dar uno sin fuente.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional

#: Mes de las cifras · se muestra al usuario junto a cada conversión.
ACTUALIZADO = "2026-11"

#: Pesos colombianos por 1 unidad de cada moneda, redondeados.
#:
#: USD: TRM del 17 al 19 de noviembre de 2026 (Superintendencia Financiera,
#: reportada por Portafolio/RCN: 3.309–3.327). EUR: cotización del 18-11-2026
#: (Portafolio, ~3.626). GBP, CAD, AUD, NZD y CHF: cruzadas contra el dólar con
#: las paridades de noviembre de 2026; son las menos firmes de la tabla.
#: Se redondean a 50/100 pesos: más decimales sugerirían una precisión que una
#: cifra mensual no tiene.
TASAS_REFERENCIA: Dict[str, int] = {
    "COP": 1,
    "USD": 3300,
    "EUR": 3600,
    "GBP": 4300,
    "CAD": 2400,
    "AUD": 2200,
    "NZD": 1900,
    "CHF": 3900,
}


@dataclass(frozen=True)
class CostoPais:
    """Lo que cuesta vivir y tramitar la visa de estudiante en un país."""

    moneda: str
    #: Costo de vida de un estudiante solo, por 12 meses, en `moneda`.
    vida_anual: int
    #: Trámite migratorio de estudiante (una vez), en `moneda`.
    visa: int
    #: Qué incluye la cifra de visa · se le muestra al usuario.
    visa_detalle: str
    #: Si `visa` se cobra por cada año de estudio (Reino Unido: el recargo de
    #: salud IHS se paga por año). Para el resto es un pago único.
    visa_por_anio: int = 0


# Clave = ISO de `app.services.lugares.pais_canonico`, así "UK", "Reino Unido"
# y "United Kingdom" caen en la misma fila sin repetirla.
COSTOS_POR_PAIS: Dict[str, CostoPais] = {
    # IRCC · fondos para gastos de vida, solicitante solo fuera de Quebec,
    # solicitudes desde el 1-sep-2026: CAD 23.448. Visa: permiso de estudio
    # CAD 150 + biometría CAD 85 (canada.ca, tarifas de inmigración).
    "CA": CostoPais("CAD", 23448, 235, "Permiso de estudio y biometría"),
    # Home Affairs · requisito de costo de vida (subclass 500): AUD 29.710 por
    # 12 meses. Tarifa de la visa desde el 1-jul-2026: AUD 2.500.
    "AU": CostoPais("AUD", 29710, 2500, "Visa de estudiante (subclass 500)"),
    # UKVI · "maintenance" fuera de Londres: £1.171/mes (Londres £1.529/mes);
    # 12 meses fuera de Londres ≈ £14.000. Visa de estudiante £558 (desde el
    # 8-abr-2026) + recargo de salud IHS £776 por cada año (gov.uk).
    "GB": CostoPais(
        "GBP", 14000, 558, "Visa de estudiante y recargo de salud (IHS) del año",
        visa_por_anio=776,
    ),
    # Auswärtiges Amt · cuenta bloqueada (Sperrkonto) 2026: €992/mes = €11.904
    # al año. Visa nacional de estudiante: €75.
    "DE": CostoPais("EUR", 11904, 75, "Visa nacional de estudiante"),
    # Campus France · recursos mínimos: €615/mes ≈ €7.400 al año. Visa de
    # larga estancia €50 + validación OFII €50.
    "FR": CostoPais("EUR", 7400, 100, "Visa de larga estancia y validación"),
    # Extranjería · medios económicos = 100% del IPREM (~€600/mes) ≈ €7.200 al
    # año. Tasa de la visa nacional de estudios: ~€80.
    "ES": CostoPais("EUR", 7200, 80, "Visa nacional de estudios"),
    # Immigration Service Delivery (irishimmigration.ie) · cursos de más de 8
    # meses: €10.000 por año. Visa D de estudio: €60 (entrada única).
    "IE": CostoPais("EUR", 10000, 60, "Visa de estudio"),
    # Immigration New Zealand · fondos de manutención: NZD 20.000 por año.
    # Tarifa de la visa de estudiante: NZD 850 (dato de IDP 2026, sin
    # confirmación oficial todavía · es la cifra más floja de la tabla).
    "NZ": CostoPais("NZD", 20000, 850, "Visa de estudiante"),
    # Estados Unidos no publica un mínimo. USD 18.000 es una estimación
    # redondeada del costo de vida fuera del campus (vivienda, comida,
    # transporte) que publican las universidades en su "cost of attendance".
    # Visa F-1: tarifa MRV USD 185 + SEVIS I-901 USD 350 (travel.state.gov,
    # ice.gov). No incluye la "visa integrity fee" de USD 250: a mediados de
    # 2026 todavía no se estaba cobrando.
    "US": CostoPais("USD", 18000, 535, "Visa F-1 y tarifa SEVIS"),
}


def tasa(moneda: Optional[str]) -> Optional[int]:
    """Pesos por unidad, o `None` si la moneda no está en la tabla."""
    if not moneda:
        return None
    return TASAS_REFERENCIA.get(moneda.strip().upper())


def redondear_cop(valor: float) -> int:
    """Redondea pesos a una cifra que no aparente precisión.

    Arriba de un millón se redondea a los cien mil (45.237.811 → 45.200.000):
    con tasas mensuales y costos de vida de referencia, el último dígito
    honesto está ahí. Debajo, a los mil.
    """
    if valor >= 1_000_000:
        return int(round(valor / 100_000) * 100_000)
    return int(round(valor / 1_000) * 1_000)


def a_cop(monto: Optional[float], moneda: Optional[str]) -> Optional[int]:
    """Equivalente aproximado en pesos, o `None` si no se puede convertir."""
    if monto is None:
        return None
    t = tasa(moneda)
    if t is None:
        return None
    return redondear_cop(float(monto) * t)


def convertir(monto: Optional[float], de: Optional[str], a: Optional[str]) -> Optional[float]:
    """Convierte entre dos monedas pasando por el peso · sin redondear."""
    if monto is None:
        return None
    t_de, t_a = tasa(de), tasa(a)
    if t_de is None or t_a is None:
        return None
    return float(monto) * t_de / t_a


def _redondear(valor: float) -> int:
    """Montos en moneda extranjera a la centena · mismo criterio que en pesos."""
    if valor >= 1000:
        return int(round(valor / 100) * 100)
    return int(round(valor))


def _linea(monto: Optional[float], moneda: str) -> Optional[Dict[str, Any]]:
    if monto is None:
        return None
    return {"monto": _redondear(monto), "moneda": moneda, "cop": a_cop(monto, moneda)}


def costo_pais(pais: Optional[str]) -> Optional[CostoPais]:
    from app.services.lugares import pais_canonico

    canonico = pais_canonico(pais)
    return COSTOS_POR_PAIS.get(canonico.iso) if canonico else None


def costo_estimado(
    *,
    pais: Optional[str],
    matricula: Optional[int],
    moneda: Optional[str],
    duracion_meses: Optional[int],
    vida_ciudad_usd_anual: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Matrícula + vida + visa, estimado y en pesos · o `None` si el país no está.

    El periodo es **un año** para programas de 12 meses o más (la matrícula se
    prorratea: una carrera de 48 meses que cuesta 120.000 son 30.000 por año), y
    **el programa entero** para los más cortos (un curso de 3 meses no se
    multiplica a un año de vida).

    El total sólo existe si se conoce la matrícula. Sin ella se devuelven vida y
    visa —que sirven igual para planear— y `total` en `None`: sumar sólo lo que
    sí sabemos daría una cifra que parece completa y no lo es (mismo criterio
    que `roi_service`).
    """
    ref = costo_pais(pais)
    if ref is None:
        return None

    meses = duracion_meses if duracion_meses and duracion_meses > 0 else None
    corto = meses is not None and meses < 12
    fraccion = (meses / 12.0) if corto else 1.0

    # La cifra de la ciudad, si la agencia la cargó en el catálogo, le gana a
    # la del país: Londres o Nueva York cuestan bastante más que el mínimo.
    if vida_ciudad_usd_anual:
        vida = _linea(vida_ciudad_usd_anual * fraccion, "USD")
    else:
        vida = _linea(ref.vida_anual * fraccion, ref.moneda)
    visa = _linea(ref.visa + ref.visa_por_anio * (1.0 if not corto else fraccion), ref.moneda)

    moneda_m = (moneda or "").strip().upper() or None
    linea_matricula = None
    if matricula is not None and tasa(moneda_m) is not None:
        if corto:
            anual = float(matricula)
        elif meses is not None:
            anual = float(matricula) * 12.0 / meses
        else:
            # Sin duración no se sabe si el precio es del año o de la carrera
            # entera; dividir sería adivinar. Sin matrícula anual, sin total.
            anual = None
        if anual is not None:
            linea_matricula = _linea(anual, moneda_m)

    total = None
    if linea_matricula is not None:
        # El total va en la moneda del precio original (lo que la familia ve en
        # la ficha) y en pesos. Se suma sobre los valores sin redondear.
        partes_cop = [
            float(linea_matricula["monto"]) * tasa(moneda_m),
            float(vida["monto"]) * tasa(vida["moneda"]),
            float(visa["monto"]) * tasa(visa["moneda"]),
        ]
        total_cop = sum(partes_cop)
        total = {
            "monto": _redondear(total_cop / tasa(moneda_m)),
            "moneda": moneda_m,
            "cop": redondear_cop(total_cop),
        }

    return {
        "periodo": "programa" if corto else "anio",
        "meses": meses if corto else 12,
        "matricula": linea_matricula,
        "vida": vida,
        "visa": {**visa, "detalle": ref.visa_detalle},
        "total": total,
        "actualizado": ACTUALIZADO,
    }


def precio_en_cop(minimo: Optional[int], maximo: Optional[int], moneda: Optional[str]) -> Optional[Dict[str, Any]]:
    """El rango de precio del catálogo en pesos aproximados · `None` sin precio."""
    if minimo is None or maximo is None:
        return None
    lo, hi = a_cop(minimo, moneda), a_cop(maximo, moneda)
    if lo is None or hi is None:
        return None
    return {"min": lo, "max": hi, "actualizado": ACTUALIZADO}
