import pandas as pd
import pytest

from clinics import sis


def sheet(rows):
    width = max(len(r) for r in rows)
    return pd.DataFrame([list(r) + [None] * (width - len(r)) for r in rows])


YEARS = ["Isapres", 2024.0, 2025.0]


def series_book():
    return {
        "Cartera Anual de Isapre": sheet(
            [
                ["CUADRO 2.1.1"],
                ["COTIZANTES VIGENTES DEL SISTEMA ISAPRE EN DICIEMBRE DE CADA AÑO"],
                YEARS,
                ["Abiertas", 1500, 1450],
                ["Total Sistema", 1600, 1550],
                ["CUADRO 2.1.2"],
                ["CARGAS VIGENTES DEL SISTEMA ISAPRE EN DICIEMBRE DE CADA AÑO"],
                YEARS,
                ["Total Sistema", 1000, 950],
            ]
        ),
        "Suscripción y Desahucios": sheet(
            [
                ["CUADRO 2.10.1"],
                ["SUSCRIPCIONES Y DESAHUCIOS DE CONTRATOS DEL SISTEMA ISAPRE "],
                ["Contratos", 2024.0, 2025.0],
                ["Suscripciones", 140, 170],
                ["Desahucios", 228, 210],
                ["CUADRO 2.10.2"],
                [" DESAHUCIOS DE CONTRATOS DEL SISTEMA ISAPRE POR TIPO "],
                ["Desahucios", 2024.0, 2025.0],
                ["Voluntarios", 181, 166],
                ["Por parte de la Isapre", 43, 40],
            ]
        ),
        "Cotización Pactada promedio": sheet(
            [
                ["CUADRO 2.3.1"],
                ["COTIZACIÓN PACTADA PROMEDIO DEL SISTEMA ISAPRE "],
                ["Isapres", None, 2024.0, 2025.0],
                ["Total Sistema", None, 214, 238],
                ["CUADRO 2.3.2"],
                ["COTIZACIÓN PACTADA PROMEDIO DEL SISTEMA ISAPRE POR REGIÓN"],
                ["Regiones", None, 2024.0, 2025.0],
                ["Total Sistema", None, 999, 999],
            ]
        ),
        "Renta Imponible promedio": sheet(
            [["CUADRO 2.4"], ["RENTA IMPONIBLE PROMEDIO DE COTIZANTES"], YEARS, ["Total Sistema", 2400, 2500]]
        ),
    }


def month_book():
    header = ["Cód.", "Isapre", "N° Contratos Suscritos", "N°\nDesahucios Voluntarios"]
    header += ["N° Total Desahucios por parte de la Isapre", "N° Total Desahucios"]
    total = sheet([["CUADRO N° 1"], ["TOTAL 2026"], header, ["-", "Total Sistema", 172, 145, 24, 172]])
    filled = sheet([["x"], header, ["-", "Total Sistema", 20, 15, 3, 18]])
    empty = sheet([["x"], header, ["-", "Total Sistema", 0, 0, 0, 0]])
    return {"Enero": filled, "Febrero": filled, "Marzo": empty, "TOTAL": total}


def test_members_reads_by_label_and_appends_year_to_date():
    m = sis.members(series_book(), month_book()).set_index("period")
    assert m.loc["2025", "members"] == 1550 and m.loc["2025", "beneficiaries"] == 2500
    assert m.loc["2025", "premium_real"] == 238  # the system table, not the regional one
    assert m.loc["2025", "premium_to_wage"] == pytest.approx(238 / 2500)
    assert m.loc["2024", "net_contracts"] == -88 and m.loc["2025", "terminated_by_isapre"] == 40
    ytd = m.loc["2026 to February"]
    assert ytd["months"] == 2 and ytd["net_contracts"] == 0 and ytd["terminated_by_member"] == 145


def test_copay_from_amounts_not_published_percentage():
    rows = [
        ["CUADRO 3.3.1"],
        ["Nº DE PRESTACIONES OTORGADAS POR EL SISTEMA ISAPRES "],
        ["Prestaciones(en miles)", 2020.0, 2021.0],
        ["Monto facturado Anual (mill $ )"],
        ["Atenciones médicas", 300, 4.0e11],
        ["Monto total facturado", 1000, 3.0e12],
        ["Monto bonificado Anual (mill $)"],
        ["Atenciones médicas", 200, 2.4e11],
        ["Monto total bonificado", 690, 2.01e12],
        ["Porcentaje de bonificación"],
        ["Total prestaciones", 0.69, 0.609],  # 2021 is wrong in the source
    ]
    c = sis.copay({"Resumen Prestaciones 2001-2025": sheet(rows)}).set_index(["year", "service"])["paid_by_member"]
    assert c[(2021, "All services")] == pytest.approx(0.33)
    assert c[(2020, "Medical consultations")] == pytest.approx(1 / 3)


def test_financials_and_newest_file():
    head = ["Cód.", "Isapre", "Estándar Legal de Patrimonio\n(veces)", None, "Estándar Legal de Liquidez (veces)", None]
    head += ["Estándar Legal de Garantía (%)", None]
    book = {
        "Indic. Fin. comparados Isapre": sheet(
            [
                ["Cód.", "Isapre", "Liquidez", None, "Endeudamiento", None, "Rentabilidad del Capital", None],
                [None, None, 2025, 2026, 2025, 2026, 2025, 2026],
                ["-", "Total Sistema", 0.6, 0.7, 2.3, 2.1, -0.02, 0.08],
            ]
        ),
        "Estándares Legales comparados": sheet(
            [head, [None, None, 2025, 2026, 2025, 2026, 2025, 2026], ["99", "Banmédica S.A.", 0.41, 0.47, 0.95, 0.89]]
            + [["-", "Total Sistema", 0.68, 0.81, 1.08, 1.15, 1.04, 1.04]]
        ),
    }
    with pytest.raises(StopIteration):  # a missing measure is a layout error, not a silent gap
        sis.financials(book, "junio-2026")
    assert sis._sort_key("junio-2026") > sis._sort_key("marzo-2026") > sis._sort_key("diciembre-2025")
