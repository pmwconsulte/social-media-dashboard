import ast
from pathlib import Path

import pandas as pd

from ai_engine import gerar_relatorio_executivo


APP_PATH = Path(__file__).resolve().parents[1] / "app.py"


def _load_application_translation_functions():
    """Load the real translation definitions from app.py without importing the Dash app."""
    tree = ast.parse(APP_PATH.read_text(encoding="utf-8"))
    required_nodes = []

    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "EN_TRANSLATIONS"
            for target in node.targets
        ):
            required_nodes.append(node)
        elif isinstance(node, ast.FunctionDef) and node.name in {
            "traduzir_texto",
            "traduzir_saida",
        }:
            required_nodes.append(node)

    names = {
        node.targets[0].id
        for node in required_nodes
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
    }
    functions = {
        node.name for node in required_nodes if isinstance(node, ast.FunctionDef)
    }
    assert "EN_TRANSLATIONS" in names
    assert {"traduzir_texto", "traduzir_saida"}.issubset(functions)

    namespace = {}
    module = ast.Module(body=required_nodes, type_ignores=[])
    exec(compile(module, str(APP_PATH), "exec"), namespace)
    return namespace["traduzir_texto"], namespace["traduzir_saida"]


def _sample_report_data():
    dates = pd.date_range("2026-11-01", periods=14, freq="D")
    return pd.DataFrame(
        {
            "data": dates,
            "seguidores": [1000 + (index * 100 // 13) for index in range(14)],
            "alcance": [4500 + (index * 500 // 13) for index in range(14)],
            "engajamento": [12.0] * 14,
        }
    )


def test_application_translation_function_translates_sections_and_dynamic_values():
    traduzir_texto, _ = _load_application_translation_functions()

    examples = {
        "RELATÓRIO EXECUTIVO": "AI EXECUTIVE REPORT",
        "DESEMPENHO DA CONTA": "ACCOUNT PERFORMANCE",
        "ANÁLISE INTELIGENTE": "INTELLIGENT ANALYSIS",
        "RECOMENDAÇÕES PARA A SUA ESTRATÉGIA": "STRATEGIC RECOMMENDATIONS",
        "Seguidores atuais: 200": "Current followers: 200",
        "Maior alcance diário: Dados indisponíveis":
            "Highest daily reach: Data unavailable",
        "Score IA indisponível: são necessários pelo menos 7 dias válidos (actualmente 0).":
            "AI Score unavailable: at least 7 valid days are required (currently 0).",
        "Score IA: 52/100 — Muito Bom (calculado com 14 dias válidos)":
            "AI Score: 52/100 — Very Good (calculated with 14 valid days)",
        "QUALIDADE E CONFIANÇA": "DATA QUALITY AND CONFIDENCE",
    }

    for source, expected in examples.items():
        assert traduzir_texto(source) == expected

    # Protect the English word "Data" from the Portuguese chart-label mapping.
    assert traduzir_texto("Maior alcance diário: Dados indisponíveis") == (
        "Highest daily reach: Data unavailable"
    )
    assert traduzir_texto("Data") == "Date"
    assert traduzir_texto(None) is None


def test_real_executive_report_is_translated_end_to_end():
    traduzir_texto, _ = _load_application_translation_functions()

    report_pt = gerar_relatorio_executivo(_sample_report_data())
    report_en = traduzir_texto(report_pt)

    assert "RELATÓRIO EXECUTIVO" in report_pt
    assert "AI EXECUTIVE REPORT" in report_en
    assert "ACCOUNT PERFORMANCE" in report_en
    assert "INTELLIGENT ANALYSIS" in report_en
    assert "STRATEGIC RECOMMENDATIONS" in report_en
    assert "Current followers: 1,100" in report_en
    assert "Reach on the latest day with consolidated data:" in report_en
    assert "Highest daily reach in the period:" in report_en
    assert "Average engagement rate: 12.00%" in report_en
    assert "Follower growth during the period:" in report_en
    assert "AI Score:" in report_en
    assert "Fair" in report_en
    assert "Strength: the average engagement rate is 12.00%" in report_en
    assert "the highest observed daily reach was" in report_en
    assert "the audience grew" in report_en
    assert "Note: conclusions reflect only the official data available" in report_en

    # These Portuguese report labels must not leak into the English output.
    for untranslated in (
        "DESEMPENHO DA CONTA",
        "ANÁLISE INTELIGENTE",
        "RECOMENDAÇÕES PARA A SUA ESTRATÉGIA",
        "Seguidores atuais:",
        "Taxa média de interação:",
        "Crescimento de seguidores",
        "Nota:",
    ):
        assert untranslated not in report_en


def test_application_output_translator_handles_nested_callback_values():
    _, traduzir_saida = _load_application_translation_functions()

    value = (
        "📋 Relatório Executivo IA",
        ["Seguidores", "Alcance"],
        {"label": "🔗 Conectar Redes"},
    )

    assert traduzir_saida(value, "en") == (
        "📋 AI Executive Report",
        ["Followers", "Reach"],
        {"label": "🔗 Connect Social Accounts"},
    )
    assert traduzir_saida(value, "pt") == value


def test_data_quality_notes_are_translated_by_application_function():
    traduzir_texto, _ = _load_application_translation_functions()

    source = (
        "A taxa de interação apresentada é agregada para os últimos 28 dias. "
        "Histórico insuficiente: existe apenas um dia de dados."
    )
    assert traduzir_texto(source) == (
        "The displayed engagement rate is aggregated for the last 28 days. "
        "Insufficient history: data is available for only one day."
    )
