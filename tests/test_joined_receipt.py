"""Comprovante que junta várias vendas do mesmo cliente (comprou fiado ontem e de novo hoje)."""
from datetime import timedelta

import pytest

from app.services import customers as csvc
from app.services import products as pvc

from .conftest import TODAY
from .test_web import app, client, db, post, post_json  # noqa: F401  (fixtures)


@pytest.fixture
def shop(client, db):
    pa = pvc.create_product(db, pvc.ProductInput(name="Vestido floral", price_cents=18900, cost_cents=7531, initial_stock=20))
    pb = pvc.create_product(db, pvc.ProductInput(name="Brinco prata", price_cents=8900, cost_cents=3177, initial_stock=20))
    c = csvc.create_customer(db, csvc.CustomerInput(name="Marina Souza", phone="(11) 91234-5678"))
    other = csvc.create_customer(db, csvc.CustomerInput(name="Outra Pessoa"))
    return pa, pb, c, other


def sale(client, customer, product, qty=1, paid="0", due_days=10):
    payload = {"items": [{"product_id": product.id, "quantity": qty}], "customer_id": customer.id,
               "paid": paid, "payment_method": "pix" if paid != "0" else ""}
    if due_days is not None:
        payload["due_date"] = (TODAY + timedelta(days=due_days)).isoformat()
    r = post_json(client, "/vendas/nova", payload)
    assert r.status_code == 200, r.get_json()
    return int(r.get_json()["redirect"].rsplit("/", 1)[1])


def test_joins_all_open_sales_of_the_customer_with_the_right_totals(client, shop):
    pa, pb, c, _ = shop
    s1 = sale(client, c, pa, paid="50", due_days=5)          # 189,00 - 50,00 = falta 139,00
    s2 = sale(client, c, pb, qty=2, due_days=12)             # 178,00, nada pago
    paid_off = sale(client, c, pb, paid="89", due_days=None)  # quitada: fica de fora
    page = client.get(f"/clientes/{c.id}/comprovante").get_data(as_text=True)
    for needle in ("Comprovante de compras", "2 vendas", "Marina Souza", "Vestido floral", "Brinco prata",
                   f"Venda Nº {s1:06d}", f"Venda Nº {s2:06d}", "R$ 367,00", "R$ 50,00", "R$ 317,00",
                   "Falta pagar", "Reconheço dever", "nos vencimentos indicados acima", "Documento sem valor fiscal"):
        assert needle in page, needle
    assert f"Nº {paid_off:06d}" not in page
    assert "7531" not in page and "75,31" not in page          # custo nunca vai para o papel


def test_chosen_sales_only_and_never_from_another_customer_or_cancelled(client, shop):
    pa, pb, c, other = shop
    s1, s2, s3 = sale(client, c, pa), sale(client, c, pb), sale(client, c, pb)
    foreign = sale(client, other, pa)
    post(client, f"/vendas/{s3}/cancelar", {"reason": "erro"})
    page = client.get(f"/clientes/{c.id}/comprovante?venda={s1}&venda={s3}&venda={foreign}").get_data(as_text=True)
    assert f"Venda Nº {s1:06d}" in page and "1 venda" in page
    assert f"Nº {s2:06d}" not in page and f"Nº {s3:06d}" not in page and f"Nº {foreign:06d}" not in page
    assert "a pagar até" in page                                   # um vencimento só: diz a data
    link = client.get(f"/clientes/{c.id}/comprovante?vendas={s1},{s2}").get_data(as_text=True)
    assert f"Venda Nº {s1:06d}" in link and f"Venda Nº {s2:06d}" in link


def test_format_switch_keeps_the_chosen_sales(client, shop):
    pa, pb, c, _ = shop
    s1, s2 = sale(client, c, pa), sale(client, c, pb)
    page = client.get(f"/clientes/{c.id}/comprovante?venda={s1}&venda={s2}").get_data(as_text=True)
    assert f"venda={s1}&amp;venda={s2}&amp;formato=termico" in page
    thermal = client.get(f"/clientes/{c.id}/comprovante?venda={s1}&venda={s2}&formato=termico").get_data(as_text=True)
    assert "size: 80mm" in thermal and f"Venda Nº {s2:06d}" in thermal


def test_pix_block_uses_the_joined_amount(client, shop):
    pa, pb, c, _ = shop
    post(client, "/configuracoes", {"business_name": "Loja", "pix_key": "loja@pix.com"})
    sale(client, c, pa, paid="89")                              # falta 100,00
    sale(client, c, pb)                                         # falta 89,00
    page = client.get(f"/clientes/{c.id}/comprovante").get_data(as_text=True)
    assert "loja@pix.com" in page and "valor R$ 189,00" in page


def test_nothing_open_or_nothing_marked_goes_back_with_a_message(client, shop):
    pa, pb, c, _ = shop
    r = client.get(f"/clientes/{c.id}/comprovante", follow_redirects=True)
    assert "Não há venda em aberto" in r.get_data(as_text=True)
    sale(client, c, pa)
    r = client.get(f"/clientes/{c.id}/comprovante?escolha=1", follow_redirects=True)
    assert "Marque pelo menos uma venda" in r.get_data(as_text=True)
    assert client.get("/clientes/999999/comprovante").status_code == 302
    assert client.get(f"/clientes/{c.id}/comprovante?vendas=lixo,99999999999999999").status_code == 200   # ignora o que não é número


def test_customer_page_and_sale_page_offer_the_joined_receipt(client, shop):
    pa, pb, c, _ = shop
    s1 = sale(client, c, pa)
    cust = client.get(f"/clientes/{c.id}").get_data(as_text=True)
    assert "Comprovante das vendas marcadas" not in cust                      # uma venda só: nada para juntar
    assert "junto com" not in client.get(f"/vendas/{s1}").get_data(as_text=True)
    s2 = sale(client, c, pb)
    cust = client.get(f"/clientes/{c.id}").get_data(as_text=True)
    assert "Comprovante das vendas marcadas" in cust and 'form="juntar"' in cust and f'value="{s2}"' in cust
    detail = client.get(f"/vendas/{s2}").get_data(as_text=True)
    assert "Comprovante junto com a outra venda em aberto" in detail and f"vendas={s1},{s2}" in detail


def test_joined_receipt_requires_login(app):
    r = app.test_client().get("/clientes/1/comprovante")
    assert r.status_code == 302 and r.headers["Location"].endswith(("/entrar", "/configurar"))   # nunca abre sem login
