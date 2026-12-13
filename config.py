# ============================================================
#  ERASMUS LA HELPER — CONFIGURAZIONE
# ============================================================
#
import os

POLLINATIONS_URL = "https://text.pollinations.ai/openai"
COMPLETION_URL = os.getenv("LAHELPER_COMPLETION_URL", POLLINATIONS_URL)
COMPLETION_MODEL = os.getenv("LAHELPER_MODEL", "openai")

# ============================================================
#  Impostazioni avanzate (opzionali)
# ============================================================

# Soglia di somiglianza per considerare due corsi "sovrapponibili"
# Valore tra 0 e 100 (default: 60)
MATCH_THRESHOLD = 60

# Porta su cui gira il server locale
SERVER_PORT = 5050
