# syntax=docker/dockerfile:1
# Odoo 20 Community for the Dominican Republic: l10n_do_fiscal, l10n_do_dgii_reports, l10n_do_pos, and l10n_do_pos_self_order.
# l10n_do_dgii_reports_enterprise needs Enterprise's l10n_do_reports, so this Community image excludes it.
#
# Configuration: https://github.com/indexa-labs/dockerdoo#configuration

FROM ghcr.io/indexa-labs/dockerdoo:20.0.20261024@sha256:cbaceb8053dfb0aefd1b5c0bb3d6b6bf7658ae992757b0f3b6dd01701e72f588

COPY --chown=odoo:odoo l10n_do_fiscal /mnt/extra-addons/odoo-dominicana/l10n_do_fiscal
COPY --chown=odoo:odoo l10n_do_dgii_reports /mnt/extra-addons/odoo-dominicana/l10n_do_dgii_reports
COPY --chown=odoo:odoo l10n_do_pos /mnt/extra-addons/odoo-dominicana/l10n_do_pos
COPY --chown=odoo:odoo l10n_do_pos_self_order /mnt/extra-addons/odoo-dominicana/l10n_do_pos_self_order

ENV PGUSER=odoo \
    PGDATABASE=odoo \
    AUTO_INIT=1 \
    AUTO_UPGRADE=1 \
    INIT_MODULES=l10n_do_fiscal,l10n_do_pos,sale_management,purchase \
    INIT_COUNTRY=DO \
    INIT_LANGUAGE=es_DO \
    ODOO_PROXY_MODE=True

ARG REVISION=unknown
LABEL org.opencontainers.image.source="https://github.com/indexa-labs/odoo-dominicana" \
      org.opencontainers.image.revision="$REVISION"
