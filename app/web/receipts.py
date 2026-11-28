"""Comprovantes para imprimir: venda (A4 ou bobina de 80 mm), recibo de pagamento e várias vendas de um cliente juntas.
Nunca mostram custo nem margem. Páginas independentes (sem menu), pensadas para o papel."""
from __future__ import annotations

from flask import Blueprint, flash, redirect, render_template, request, url_for
from sqlalchemy import select

from .. import clock
from ..domain.extenso import reais
from ..domain.text import MAX_ID
from ..models import Customer, Payment, Sale
from ..services import settings as settings_svc
from .helpers import audit_event, db

bp = Blueprint("receipts", __name__)


def _format() -> str:
    return "termico" if request.args.get("formato") == "termico" else "a4"


def thermal_height_mm(items: int, payments: int, owes: bool, extra_lines: int = 0) -> int:
    """Altura da bobina (80 mm de largura) estimada pelo conteúdo. O Chromium não aceita `size: 80mm auto`,
    então a altura é declarada: calibrada pela renderização real e um pouco folgada, para nunca quebrar em
    duas páginas. 150 = cabeçalho, dados, totais e rodapé; cada item ocupa ~19 mm."""
    return int(150 + 19 * items + ((14 + 9 * payments) if payments else 0) + (45 if owes else 0) + 6 * extra_lines + 10)


def _sellers(sale: Sale) -> list[str]:
    """Quem vendeu, para o comprovante (uma pessoa por venda)."""
    return [sale.seller.name] if sale.seller else []


@bp.get("/vendas/<int:sale_id>/comprovante")
def sale(sale_id: int):
    s = db().get(Sale, sale_id)
    if s is None:
        flash("Venda não encontrada.", "error")
        return redirect(url_for("sales.index"))
    cfg = settings_svc.load(db())
    audit_event("comprovante_venda", f"#{sale_id}")
    payments = [p for p in s.payments if not p.voided]
    owes = s.remaining_cents > 0 and s.customer is not None and not s.cancelled
    page_h = thermal_height_mm(len(s.items), len(payments) if not s.cancelled else 0, owes,
                               (2 if s.notes else 0) + (2 if s.cancelled else 0) + (1 if s.discount_cents else 0)
                               + (4 if cfg["pix_key"] and s.remaining_cents > 0 and not s.cancelled else 0))
    return render_template("receipt/sale.html", sale=s, cfg=cfg, fmt=_format(), sellers=_sellers(s),
                           payments=payments, now=clock.now(), page_h=page_h)


@bp.get("/pagamentos/<int:payment_id>/recibo")
def payment(payment_id: int):
    p = db().get(Payment, payment_id)
    if p is None:
        flash("Pagamento não encontrado.", "error")
        return redirect(url_for("sales.index"))
    if p.voided:
        flash("Este pagamento foi desfeito e não tem recibo.", "error")
        return redirect(url_for("sales.detail", sale_id=p.sale_id))
    sale = p.sale
    valid = sorted((x for x in sale.payments if not x.voided), key=lambda x: (x.paid_at, x.id))
    paid_until_here = sum(x.amount_cents for x in valid if (x.paid_at, x.id) <= (p.paid_at, p.id))
    cfg = settings_svc.load(db())
    audit_event("recibo_pagamento", f"#{payment_id}")
    return render_template("receipt/payment.html", p=p, sale=sale, cfg=cfg, fmt=_format(), now=clock.now(), page_h=140 + (26 if cfg["pix_key"] and max(sale.total_cents - paid_until_here, 0) > 0 and not sale.cancelled else 0),
                           balance_after=max(sale.total_cents - paid_until_here, 0), words=reais(p.amount_cents))


MAX_JOINED = 60   # vendas num comprovante só; mais que isso não cabe num papel que alguém leia


def _sale_ids() -> set[int]:
    """`?venda=12&venda=15` (caixas marcadas) ou `?vendas=12,15` (link)."""
    raw = request.args.getlist("venda") + request.args.get("vendas", "").split(",")
    return {int(x) for x in (r.strip() for r in raw) if x.isdigit() and 0 < int(x) <= MAX_ID}


@bp.get("/clientes/<int:customer_id>/comprovante")
def customer(customer_id: int):
    """Um comprovante só para várias vendas do mesmo cliente (ex.: comprou fiado ontem e de novo hoje).
    Sem escolha, junta todas as vendas em aberto do cliente. Vendas canceladas nunca entram."""
    c = db().get(Customer, customer_id)
    if c is None:
        flash("Cliente não encontrado.", "error")
        return redirect(url_for("customers.index"))
    ids = _sale_ids()
    if request.args.get("escolha") and not ids:     # veio das caixas de marcar, mas nenhuma marcada
        flash("Marque pelo menos uma venda para o comprovante.", "error")
        return redirect(url_for("customers.detail", customer_id=customer_id))
    q = (select(Sale).where(Sale.customer_id == customer_id, Sale.cancelled_at.is_(None))
         .order_by(Sale.sale_date, Sale.id))
    if ids:
        q = q.where(Sale.id.in_(ids))
    sales = list(db().scalars(q))
    if not ids:
        sales = [s for s in sales if s.remaining_cents > 0]
    if not sales:
        flash("Não há venda em aberto deste cliente para juntar no comprovante.", "error")
        return redirect(url_for("customers.detail", customer_id=customer_id))
    if len(sales) > MAX_JOINED:
        flash(f"Dá para juntar até {MAX_JOINED} vendas num comprovante. Marque menos vendas.", "error")
        return redirect(url_for("customers.detail", customer_id=customer_id))
    cfg = settings_svc.load(db())
    total = sum(s.total_cents for s in sales)
    paid = sum(s.paid_cents for s in sales)
    remaining = sum(s.remaining_cents for s in sales)
    dues = sorted({s.due_date for s in sales if s.remaining_cents > 0 and s.due_date})
    audit_event("comprovante_cliente", f"cliente #{customer_id} vendas={','.join(str(s.id) for s in sales)}")
    page_h = (150 + sum(30 + 19 * len(s.items) for s in sales) + 30
              + (45 if remaining > 0 else 0) + (26 if cfg["pix_key"] and remaining > 0 else 0) + 10)
    return render_template("receipt/customer.html", customer=c, sales=sales, cfg=cfg, fmt=_format(), now=clock.now(),
                           total=total, paid=paid, remaining=remaining, dues=dues, page_h=page_h)

