# Bot Discord

Questo bot usa il token già configurato nel Secret `DISCORD_TOKEN` e sincronizza
i comandi nel server indicato da `DISCORD_GUILD_ID`.

## Comandi disponibili

- `/ticket` — disponibile agli amministratori; pubblica il pannello con la scelta tra
  Boost, Matcherino e Accounts.
- `/ticket-panel` — disponibile agli amministratori; pubblica il pannello permanente
  e aggiorna quello già registrato nel canale.
- `/copia-ruolo` — crea in questo server un ruolo dal nome scritto come testo, con permessi
  predefiniti e senza assegnarlo a nessuno. Scrivi `Moderator` o `@Moderator`; non incollare
  una menzione `<@&ID>`, perché contiene solo l'ID specifico del server originale. Non serve
  che il bot sia nel server sorgente; un ruolo omonimo già presente non viene modificato.
- `/config-ticket` — disponibile agli amministratori; apre menu privati con le emoji
  personalizzate presenti nel server per Boost, Matcherino, Accounts, P2, P3 e
  Ranked. Le opzioni sono divise su due pagine; ogni scelta viene salvata e applicata
  automaticamente al pannello registrato.
- `/stile-selling` — disponibile a chi può gestire i canali; applica emoji alla categoria
  `SELLING ACCOUNTS` e ai canali `tier-a` e `tier-b`, senza rinominare gli altri canali.
  I nomi finali dei canali mantengono il tier in maiuscolo prima dell'emoji:
  `TIER A 🅰️` e `TIER B 🅱️`.
- `/stile-canali` — disponibile agli utenti con permesso di gestire i canali; rinomina
  solo gli elementi già presenti nello stile `「emoji」 nome`. Non crea né elimina
  canali e lascia invariati i ticket attivi. Le emoji vengono scelte anche in base alla
  categoria e alla posizione del canale, così restano coerenti con lo stile di riferimento
  anche quando il nome è diverso.
- `/boost-completato` — disponibile allo staff; pubblica chi ha eseguito il boost, prezzo,
  servizio, tempo impiegato e una foto, senza chiedere o pubblicare il cliente.
- `/emoji` — disponibile allo staff con permesso di gestire emoji; importa un'emoji
  personalizzata esterna incollata nel formato `<:nome:ID>` o `<a:nome:ID>`.
- `/inviti` — disponibile a tutti; mostra pubblicamente i dati degli inviti propri o di un
  altro membro selezionato.

Quando entra un nuovo membro, il bot assegna automaticamente il ruolo `Member`. Se il ruolo
non esiste, prova a crearlo.

## Ruoli automatici dagli inviti

Il bot controlla gli inviti Discord del server e salva localmente quale membro ha invitato
ogni nuovo utente. Quando un invitante raggiunge almeno **5 membri ancora presenti** nel
server, riceve automaticamente il ruolo già esistente `inviter`. Gli account bot sono
esclusi. Se il numero scende sotto 5, il bot rimuove il ruolo solo quando lo aveva assegnato
automaticamente; un ruolo assegnato manualmente viene lasciato invariato.

Per questa funzione il bot deve avere:

- `Gestisci server`, per leggere gli inviti;
- `Gestisci ruoli`;
- il ruolo del bot sopra il ruolo `inviter`.

All'avvio il bot somma anche gli utilizzi storici degli inviti che Discord rende disponibili:
chi ha già raggiunto 5 utilizzi riceve subito il ruolo `inviter`, anche se quei membri sono
entrati prima dell'attivazione. Questa qualificazione storica viene conservata. Per i nuovi
ingressi il bot continua inoltre a seguire quali invitati sono ancora presenti. I conteggi
privati o aggiuntivi mostrati da Invite Tracker non vengono letti dal suo sito: vengono usati
solo i dati ufficiali degli inviti Discord.

Dal menu iniziale l'utente può scegliere:

- `🚀 Boost`, poi `⚡ P2`, `🔥 P3` oppure `🏆 Ranked`.
- `🎯 Matcherino`, che apre direttamente un ticket.
- `🛒 Accounts`, che apre un ticket privato per vendere un account di Brawl Stars.

Per P2 e P3 il modulo chiede coppe di partenza, coppe desiderate e tempo stimato.
Per Ranked chiede rank attuale, rank desiderato e numero di brawler al livello Max.
Le emoji del ticket vengono scelte direttamente tra quelle personalizzate del server,
non tra le emoji standard del dispositivo.

Quando un utente apre un ticket, il bot crea un canale privato dentro la categoria `Tickets`
e pubblica un riepilogo delle risposte compilate.
La categoria viene creata automaticamente se non esiste; vengono riconosciute sia `Ticket`
sia `Tickets`. Il pulsante di chiusura blocca il mittente e permette poi di eliminare il canale.

## Permessi richiesti

Il bot deve avere almeno:

- Visualizzare canali
- Inviare messaggi
- Incorporare link
- Leggere cronologia messaggi
- Gestire canali
- Gestire messaggi
- Gestire ruoli

Per assegnare il ruolo automaticamente deve essere attivo anche il **Server Members Intent**
nelle impostazioni del bot nel Discord Developer Portal. Il ruolo del bot deve stare sopra
`Member` nella gerarchia dei ruoli.

Il bot sincronizza i comandi direttamente nel server configurato, quindi dovrebbero comparire
quasi subito dopo l'avvio. In caso di perdita della connessione Discord, il processo prova
automaticamente a riconnettersi e riparte dopo un arresto imprevisto.