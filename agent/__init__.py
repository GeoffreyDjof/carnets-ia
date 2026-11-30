"""Agent de veille des Carnets IA : un workflow borné, typé, vérifié et tracé.

    collecte (LLM + web) → vérification HTTP (code) → rédaction (LLM) → contrôles (code)
    → critique (LLM distinct) → édition → PR → merge humain → Vercel

Point d'entrée : `python -m agent --help`.
"""
