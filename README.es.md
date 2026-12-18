[Read in English](README.md) | Español

# Odoo Dominicana

Módulos LGPL-3 independientes para la localización de República Dominicana (DGII) en [Odoo 20](https://github.com/odoo/odoo).
Puedes usar este repositorio por su cuenta, sin cuenta de ningún proveedor externo de facturación electrónica, para NCF serie B, impuestos dominicanos, consulta de RNC y cédula y reportes mensuales de la DGII.

| Módulo | Qué hace | Se instala automáticamente |
| --- | --- | --- |
| `l10n_do_fiscal` | Clasificaciones de impuestos DGII, consulta de RNC y cédula, autorizaciones de NCF serie B (`B01`, `B02`, `B04`), fecha de solo e-CF y contingencia, diarios de pago por defecto y reportes TXT 607 y 608. | Con `l10n_do` |
| `l10n_do_pos` | Elige la serie fiscal por caja del punto de venta, factura cada venta y asigna NCF serie B en línea al cobrar y en devoluciones. | Con `l10n_do_fiscal` y `point_of_sale` |
| `l10n_do_pos_self_order` | Factura las ventas del quiosco de Odoo como Factura de Consumo e imprime el NCF en el ticket. | Con `l10n_do_pos` y `pos_self_order` |
| `l10n_do_fiscal_reports` | Amplía `l10n_do_reports` de Odoo Enterprise para incluir retenciones al momento del pago y formas de pago en el 606. | Con `l10n_do_fiscal` y `l10n_do_reports` |

## Requisitos

- **Odoo 20.0.** Community ejecuta `l10n_do_fiscal`, `l10n_do_pos` y `l10n_do_pos_self_order`. Enterprise ejecuta `l10n_do_fiscal_reports`.
- **Odoo.sh o un servidor propio.** Odoo Online no admite módulos de terceros que incluyan código Python.
- **Sin paquetes de Python adicionales** más allá de las dependencias estándar de Odoo 20.0.

## Instalar

### En Odoo.sh

1. Agrega `https://github.com/indexa-labs/odoo-dominicana.git` (rama `20.0`) como submódulo de Git en tu repositorio de Odoo.sh.
2. Sube tu rama para que Odoo.sh construya con la nueva ruta de módulos.
3. Actualiza la lista de aplicaciones e instala **DGII Taxes and NCF** (`l10n_do_fiscal`). Los puentes de punto de venta, quiosco y Enterprise se instalan automáticamente cuando aplican.

### En un servidor propio

1. Clona la rama `20.0` en tu servidor:

   ```sh
   git clone --branch 20.0 https://github.com/indexa-labs/odoo-dominicana.git /mnt/extra-addons/odoo-dominicana
   ```

2. Agrega `/mnt/extra-addons/odoo-dominicana` a `addons_path` en `odoo.conf` y reinicia Odoo.
3. Activa el modo desarrollador, haz clic en **Actualizar lista de aplicaciones** e instala **DGII Taxes and NCF** (`l10n_do_fiscal`).

### Imagen Docker

El archivo `Dockerfile` incluido construye una imagen de Odoo 20.0 Community con `l10n_do_fiscal`, `l10n_do_pos` y `l10n_do_pos_self_order` (excluye `l10n_do_fiscal_reports`, que requiere Enterprise):

```sh
docker build -t odoo-dominicana:20.0 .
```

## Instalar en una base de datos existente

Odoo no permite activar comprobantes fiscales en un diario con asientos confirmados.
La instalación conserva tu historial contable sin NCF retroactivos:

- Si tu diario de ventas por defecto ya tiene asientos confirmados, la instalación crea **Facturas fiscales** (`FISC` o `FISC2`) con comprobantes fiscales y lo pone primero.
- Las cajas del punto de venta cuyo diario de facturas tiene asientos pasan a **Facturas fiscales** (salvo si usan otra moneda).
- La instalación se detiene mientras alguna caja dominicana tenga una sesión abierta. Cierra las sesiones abiertas y vuelve a instalar.
- Los impuestos de ventas sin clasificar aparecen en **Facturación › Configuración › Ajustes › República Dominicana (DGII)** como **Impuestos de ventas por clasificar**, con sugerencias de un clic para ITBIS 18 % y 16 %.

## Qué incluye

- **Autorizaciones de NCF serie B:** Registra autorizaciones de la DGII para Factura de Crédito Fiscal (`B01`, con vencimiento), Factura de Consumo (`B02`) y Nota de Crédito (`B04`), con evidencia opcional en PDF o referencia, alertas antes de agotarse y controles de fecha de solo e-CF y contingencia DGII.
- **Consulta de contribuyentes:** Consulta el directorio público de Indexa (`https://api.indexa.do/v1/taxpayers`) por RNC, cédula o nombre desde empresas, contactos y selección de cliente en el punto de venta. La consulta es informativa y configurable mediante `l10n_do_fiscal.taxpayer_directory_url`.
- **Reportes mensuales DGII:** Exportación TXT de 607 (Ventas) y 608 (Documentos anulados) en Community. Mejoras de retenciones al pago y formas de pago en 606 en Enterprise (`l10n_do_fiscal_reports`).

Consulta el `README.md` de cada módulo para conocer las reglas detalladas y los límites de evidencia.

## Soporte

Este repositorio publica versiones etiquetadas para Odoo 20.0.
Si encuentras un error o quieres proponer una mejora, abre un issue en <https://github.com/indexa-labs/odoo-dominicana/issues> o escríbenos a [hello@indexa.do](mailto:hello@indexa.do).
Incluye la versión de Odoo, la versión del módulo y los pasos para reproducir el problema.

## Licencia

LGPL-3.0-or-later. Consulta [LICENSE](LICENSE).
