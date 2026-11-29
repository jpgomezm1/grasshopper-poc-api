"""La interfaz de una pasarela de pago · lo único que el resto del backend conoce.

`pagos_service` habla con una `Pasarela` y nunca con un proveedor concreto. Hoy
la única implementación es `PasarelaSimulada`; cuando se escoja el proveedor
real (Wompi, PayU, Mercado Pago… no está decidido), se agrega su clase aquí al
lado y se registra en `obtener_pasarela()`, sin tocar endpoints, tabla ni front.

## El ciclo de un cobro

1. `crear_cobro` · el proveedor abre el cobro y devuelve su referencia y, si
   aplica, la URL o los datos de su checkout (donde la persona escribe la
   tarjeta: NUNCA en nuestro formulario ni en nuestro backend).
2. `confirmar` · cómo quedó: aprobado, rechazado o todavía pendiente. En la
   simulada lo dispara el front con los datos de prueba; en una real lo
   dispara el webhook o el regreso del checkout, y la implementación le
   pregunta al proveedor por su API (no se le cree al navegador).
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional

ESTADO_PENDIENTE = "pendiente"
ESTADO_APROBADO = "aprobado"
ESTADO_RECHAZADO = "rechazado"
# No lo produce la pasarela: lo pone quien revierte un pago simulado (ver
# `scripts/pagos_simulados.py`).
ESTADO_REVERTIDO = "revertido"


@dataclass(frozen=True)
class DatosCobro:
    referencia: str
    monto: int
    moneda: str
    descripcion: str
    correo_pagador: str
    metodo: str


@dataclass(frozen=True)
class CobroCreado:
    # La referencia del proveedor (en la simulada, la nuestra).
    referencia_proveedor: str
    # A dónde mandar a la persona para pagar · None si el pago se hace sin salir.
    url_checkout: Optional[str] = None


@dataclass(frozen=True)
class DatosConfirmacion:
    """Lo que llega al confirmar · en la simulada, los datos de prueba.

    Nunca trae un número de tarjeta completo: como mucho los últimos 4 dígitos.
    """

    ultimos4: Optional[str] = None
    banco: Optional[str] = None


@dataclass(frozen=True)
class ResultadoCobro:
    estado: str
    motivo: Optional[str] = None


class Pasarela(ABC):
    # Nombre del proveedor que se guarda en `pagos.proveedor`.
    proveedor: str = ""
    # True = no cobra de verdad · el pago queda marcado `simulado`.
    simulada: bool = False
    # True = el front puede pedir la confirmación (solo tiene sentido si es
    # simulada: en una real, creerle al navegador que pagó sería regalar planes).
    confirma_el_cliente: bool = False

    @abstractmethod
    def crear_cobro(self, datos: DatosCobro) -> CobroCreado: ...

    @abstractmethod
    def confirmar(self, referencia_proveedor: str, datos: DatosConfirmacion) -> ResultadoCobro: ...
