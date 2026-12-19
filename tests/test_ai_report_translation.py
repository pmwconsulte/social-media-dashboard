import ast
from pathlib import Path


def _translation_dictionary():
    source = Path("app.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    assignment = next(
        node for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "EN_TRANSLATIONS"
                for target in node.targets)
    )
    return ast.literal_eval(assignment.value)


def _translate(text, translations):
    for source, target in sorted(translations.items(), key=lambda item: len(item[0]), reverse=True):
        text = text.replace(source, target)
    text = text.replace("Date unavailable", "Data unavailable")
    return text


def test_executive_report_sections_are_translated():
    translations = _translation_dictionary()
    for source, expected in [
        ("RELATÓRIO EXECUTIVO", "AI EXECUTIVE REPORT"),
        ("DESEMPENHO DA CONTA", "ACCOUNT PERFORMANCE"),
        ("ANÁLISE INTELIGENTE", "INTELLIGENT ANALYSIS"),
        ("RECOMENDAÇÕES PARA A SUA ESTRATÉGIA", "STRATEGIC RECOMMENDATIONS"),
        ("QUALIDADE E CONFIANÇA", "DATA QUALITY AND CONFIDENCE"),
    ]:
        assert _translate(source, translations) == expected


def test_dynamic_report_values_and_missing_data_are_translated():
    translations = _translation_dictionary()
    examples = {
        "Seguidores atuais: 200": "Current followers: 200",
        "Maior alcance diário: Dados indisponíveis": "Highest daily reach: Data unavailable",
        "Score IA indisponível: são necessários pelo menos 7 dias válidos (actualmente 0).":
            "AI Score unavailable: at least 7 valid days are required (currently 0).",
        "Score IA: 52/100 — Muito Bom (calculado com 14 dias válidos)":
            "AI Score: 52/100 — Very Good (calculated with 14 valid days)",
    }
    for source, expected in examples.items():
        assert _translate(source, translations) == expected


def test_data_quality_notes_and_aggregated_period_are_translated():
    translations = _translation_dictionary()
    source = (
        "A taxa de interação apresentada é agregada para os últimos 28 dias. "
        "Histórico insuficiente: existe apenas um dia de dados."
    )
    translated = _translate(source, translations)
    assert translated == (
        "The displayed engagement rate is aggregated for the last 28 days. "
        "Insufficient history: data is available for only one day."
    )


def test_report_recommendations_and_disclaimer_are_translated():
    translations = _translation_dictionary()
    source = (
        "• Crescimento: a audiência variou -0.50% no período. "
        "Reforce conteúdos de descoberta e acompanhe quais publicações atraem novos seguidores. "
        "Nota: as conclusões refletem apenas os dados oficiais disponíveis para o período indicado. "
        "Projeções são estimativas, não garantias."
    )
    translated = _translate(source, translations)
    assert translated == (
        "• Growth: the audience changed by -0.50% during the period. "
        "Strengthen discovery content and track which posts attract new followers. "
        "Note: conclusions reflect only the official data available for the stated period. "
        "Projections are estimates, not guarantees."
    )
