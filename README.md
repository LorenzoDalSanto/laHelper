# Erasmus Learning Agreement Helper

Trova i cataloghi degli atenei e confronta gli insegnamenti per preparare il
Learning Agreement Erasmus. Non serve un account né una chiave API.

## Avvio

Con Python 3.10 o successivo:

```sh
python -m pip install -r requirements.txt
python app.py
```

Apri [http://localhost:5050](http://localhost:5050). In alternativa, lancia
`python AVVIA.py` per installare le dipendenze mancanti e aprire il browser.

1. Aggiungi il tuo ateneo, il corso di laurea, il livello e, se vuoi, l'anno.
2. Aggiungi una o più destinazioni. Per una ricerca più mirata puoi indicare il
   nome dell'area disciplinare usato dall'ateneo estero. Le fonti manuali
   (URL pubblico, PDF, file di testo, CSV o testo incollato) sono facoltative.
3. Premi **Cerca e confronta i corsi**. Controlla cataloghi e fonti nella scheda
   **Cataloghi**. Se la ricerca non trova un catalogo leggibile, aggiungi una
   fonte ufficiale e riprova.
4. Nella scheda **Match LA**, seleziona una destinazione per vedere i risultati
   e scaricare il PDF. Puoi modificare la soglia e ripetere il confronto.

## Fonti, modelli e limiti

- L'app cerca pagine e PDF indicizzati con Yahoo! JAPAN, usando il dominio
  ufficiale dal registro ROR quando disponibile. I cataloghi dietro login,
  generati interamente via JavaScript o non indicizzati potrebbero non emergere.
- I testi delle fonti e il profilo accademico usato nella ricerca vengono
  inviati ai rispettivi servizi esterni. Non caricare documenti riservati.
  I risultati sono suggerimenti, non una verifica di ammissibilità: controlla
  programmi, semestre, lingua, crediti e restrizioni con il coordinatore.
- Il modello gratuito predefinito è l'endpoint anonimo di Pollinations. Il
  servizio permette una richiesta ogni 45 secondi: una ricerca con più atenei
  può richiedere qualche minuto. L'app riprova dopo un limite temporaneo
  o una risposta vuota e può rianalizzare la fonte più pertinente da sola.
  Senza una risposta utilizzabile, può estrarre righe come `Basi di dati - 6 CFU` o
  CSV con intestazione `nome,ciclo,lingua,crediti,descrizione`, e confrontare
  i titoli senza AI. Le pagine non strutturate potrebbero richiedere un'altra
  fonte. Per contenere tempi e limiti del servizio, l'analisi usa estratti
  dei documenti e il confronto semantico esamina fino a 40 corsi per ateneo;
  il confronto dei titoli usa tutto il catalogo estratto.
- Chi gestisce il server può impostare `LAHELPER_COMPLETION_URL` e
  `LAHELPER_MODEL` per usare un modello gratuito compatibile con
  Chat Completions, ad esempio un Ollama locale con un modello scaricato.
  Con `LAHELPER_COMPLETION_URL=""` si disabilita l'AI. Non sono previste
  credenziali nella pagina web.

## Test

```sh
python -m pip install pytest==8.3.5
python -m pytest -q
```
