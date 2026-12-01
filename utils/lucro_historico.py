# -*- coding: utf-8 -*-
"""Lucro bruto dos meses ANTERIORES à leitura de tanque (antes de 28/07/2026).

A tela Lucro Postos Migrados (utils.lucro_migrado) depende de duas coisas que
só existem a partir do fim de julho/2026: a medição do tanque pelo ELS e a
descarga medida com a nota vinculada. Para trás não há nenhuma das duas, então
a conta aqui é a mesma média móvel, com as fontes que existem:

    vendas    vendas_xml (o cupom)               igual à tela nova
    compras   compras_historico_nfe              XML das notas de 01/01 a 06/07,
              + dfe_itens depois da última dela  importados em 01/12/2026
    estoque   vendas_posto.estoque_inicial       o que o caixa digitou no dia

A nota entra pelo dia da EMISSÃO (não há descarga para dizer quando desceu) e
o custo é o total da nota, com o ST dentro (lucro_migrado._custo_do_item).

A conta corre sempre desde o primeiro dia com nota histórica, qualquer que
seja o período pedido: assim o mesmo mês dá o mesmo número em qualquer filtro.

Este módulo não é usado por nenhuma tela além do DRE Postos - Sem CMV.
"""

from datetime import timedelta

from utils import lucro_migrado as lm


def primeiro_dia(cur, cliente_id=None):
    """Primeiro dia com nota histórica (ou None se a tabela não existe/está vazia)."""
    try:
        if cliente_id is None:
            cur.execute("SELECT MIN(DATE(dh_emissao)) AS d FROM compras_historico_nfe")
        else:
            cur.execute("SELECT MIN(DATE(dh_emissao)) AS d FROM compras_historico_nfe "
                        "WHERE cliente_id = %s", (cliente_id,))
        r = cur.fetchone()
    except Exception:
        return None
    if not r:
        return None
    return r['d'] if isinstance(r, dict) else r[0]


def _entradas(cur, cliente_id, produto_ids, ini, fim):
    """{(dia, produto_id): (litros, reais)} pela data de emissão da nota."""
    marcas = ','.join(['%s'] * len(produto_ids))
    cur.execute("""
        SELECT DATE(dh_emissao) AS d, produto_id AS pid, quantidade AS l,
               valor_item AS rs, nota_total AS nt, itens_total AS it
          FROM compras_historico_nfe
         WHERE cliente_id = %s AND DATE(dh_emissao) BETWEEN %s AND %s
           AND produto_id IN (""" + marcas + """)
    """, [cliente_id, ini, fim] + list(produto_ids))
    linhas = list(cur.fetchall())

    cur.execute("SELECT MAX(DATE(dh_emissao)) AS d FROM compras_historico_nfe "
                "WHERE cliente_id = %s", (cliente_id,))
    ultimo = cur.fetchone()['d']
    if ultimo and ultimo < fim:
        # Depois da última nota histórica valem as notas da SEFAZ (DFe).
        cur.execute("""
            SELECT DATE(doc.dh_emissao) AS d, i.classificado_produto_id AS pid,
                   i.quantidade AS l, i.valor_total AS rs,
                   doc.valor_total AS nt,
                   (SELECT SUM(x.valor_total) FROM dfe_itens x
                     WHERE x.documento_id = doc.id) AS it
              FROM dfe_itens i
              JOIN dfe_documentos doc ON doc.id = i.documento_id
             WHERE doc.cliente_id = %s
               AND DATE(doc.dh_emissao) > %s AND DATE(doc.dh_emissao) <= %s
               AND i.classificado_produto_id IN (""" + marcas + """)
               AND (doc.situacao IS NULL
                    OR UPPER(doc.situacao) NOT LIKE '%%CANCEL%%')
        """, [cliente_id, ultimo, fim] + list(produto_ids))
        linhas += list(cur.fetchall())

    ent = {}
    for r in linhas:
        ky = (r['d'], r['pid'])
        l, rs = ent.get(ky, (0.0, 0.0))
        ent[ky] = (l + lm._f(r['l']),
                   rs + lm._custo_do_item(lm._f(r['rs']), lm._f(r['nt']),
                                          lm._f(r['it'])))
    return ent


def apurar_mensal(cur, cliente_id, produto_ids, fim):
    """{(ano, mes): {produto_id: {'lucro_rs', 'venda_l', 'venda_rs', 'custo_rs'}}}

    do primeiro dia com nota histórica até `fim` (inclusive).
    """
    produto_ids = [int(p) for p in (produto_ids or [])]
    ini = primeiro_dia(cur, cliente_id)
    if not produto_ids or not ini or ini > fim:
        return {}
    # a primeira nota pode ser do dia 02: a conta abre no dia 01 do mês,
    # senão as vendas do primeiro dia ficariam de fora
    ini = ini.replace(day=1)

    venda = lm._vendas(cur, cliente_id, ini, fim)
    ent = _entradas(cur, cliente_id, produto_ids, ini, fim)
    marcas = ','.join(['%s'] * len(produto_ids))
    cur.execute("""
        SELECT data_movimento AS d, produto_id AS pid, SUM(estoque_inicial) AS l
          FROM vendas_posto
         WHERE cliente_id = %s AND estoque_inicial IS NOT NULL
           AND data_movimento BETWEEN %s AND %s
           AND produto_id IN (""" + marcas + """)
         GROUP BY data_movimento, produto_id
    """, [cliente_id, ini, fim] + list(produto_ids))
    caixa = {(r['d'], r['pid']): lm._f(r['l']) for r in cur.fetchall()}

    out = {}
    for pid in produto_ids:
        # O estoque que abre a conta não tem nota: vale o preço médio das
        # compras dos primeiros 30 dias.
        l = rs = 0.0
        for (d, p), (a, b) in ent.items():
            if p == pid and d < ini + timedelta(days=30):
                l += a
                rs += b
        custo = (rs / l) if l else 0.0
        saldo_l = caixa.get((ini, pid), 0.0)
        saldo_rs = saldo_l * custo

        d = ini
        while d <= fim:
            digitado = caixa.get((d, pid))
            if digitado is not None and d != ini:
                # o estoque do caixa corrige o litro; o custo unitário fica
                unit = (saldo_rs / saldo_l) if saldo_l > 0 else custo
                saldo_l = digitado
                saldo_rs = digitado * unit
            ent_l, ent_rs = ent.get((d, pid), (0.0, 0.0))
            saldo_l += ent_l
            saldo_rs += ent_rs
            if saldo_l > 0:
                unit = saldo_rs / saldo_l
            elif ent_l:
                unit = ent_rs / ent_l
            else:
                unit = custo
            if unit > 0:
                custo = unit
            ven_l, ven_rs = venda.get((d, pid), (0.0, 0.0, 0.0, 0.0, 0.0))[:2]
            custo_rs = ven_l * custo
            saldo_l -= ven_l
            saldo_rs -= custo_rs

            t = out.setdefault((d.year, d.month), {}).setdefault(
                pid, {'lucro_rs': 0.0, 'venda_l': 0.0, 'venda_rs': 0.0,
                      'custo_rs': 0.0})
            t['venda_l'] += ven_l
            t['venda_rs'] += ven_rs
            t['custo_rs'] += custo_rs
            t['lucro_rs'] += ven_rs - custo_rs
            d += timedelta(days=1)
    return out
