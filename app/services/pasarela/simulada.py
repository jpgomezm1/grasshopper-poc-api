"""La pasarela simulada · no cobra nada y decide el resultado de forma determinista.

Pedido de JP (2026-11-29): la pantalla de pago se construye ya, con una pasarela
simulada, porque el proveedor real todavía no se ha escogido. El pago simulado
activa el plan de una vez (riesgo asumido por JP), así que cada pago queda con
`simulado = True` para poder listarlos y revertirlos.

## Cómo se prueba un rechazo

Determinista para poder probarlo (y la pantalla lo explica):

- **Tarjeta** terminada en `0002` (la de prueba es 4000 0000 0000 0002) → rechazada.
- **Nequi** con un celular terminado en `0002` → rechazado.
- **PSE** con el banco `banco_rechazo` ("Banco de prueba · rechaza") → rechazado.
- Cualquier otra cosa → aprobado.
"""
from __future__ import annotations

from app.services.pasarela.base import (
    ESTADO_APROBADO,
    ESTADO_RECHAZADO,
    CobroCreado,
    DatosCobro,
    DatosConfirmacion,
    Pasarela,
    ResultadoCobro,
)

ULTIMOS4_QUE_RECHAZAN = "0002"
BANCO_QUE_RECHAZA = "banco_rechazo"


class PasarelaSimulada(Pasarela):
    proveedor = "simulada"
    simulada = True
    confirma_el_cliente = True

    def crear_cobro(self, datos: DatosCobro) -> CobroCreado:
        # No hay proveedor: la referencia es la nuestra y se paga sin salir.
        return CobroCreado(referencia_proveedor=datos.referencia)

    def confirmar(self, referencia_proveedor: str, datos: DatosConfirmacion) -> ResultadoCobro:
        if datos.ultimos4 == ULTIMOS4_QUE_RECHAZAN:
            return ResultadoCobro(ESTADO_RECHAZADO, "El medio de pago de prueba terminado en 0002 siempre se rechaza.")
        if datos.banco == BANCO_QUE_RECHAZA:
            return ResultadoCobro(ESTADO_RECHAZADO, "El banco de prueba que rechaza no aprobó el pago.")
        return ResultadoCobro(ESTADO_APROBADO)
