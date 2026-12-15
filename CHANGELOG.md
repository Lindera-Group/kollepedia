# Ändringslogg – Kollepedia NG

Taggarna heter `ng-vX.Y.Z` under betaperioden på kollepedia.se; `v1.0.0` blir
den första releasen när betan är över. Noterna här speglar GitHub-releaserna.
Prototypen v1 (0.5.0–0.10.0, 2024–2026) har sin egen logg i Linderå Groups
arbetsrepo.

## ng-v0.9.1 – 2026-12-15

CSV-exporten öppnas rätt i Excel: å, ä och ö visas som de ska.

### Rättat
- **CSV-exporten inleds med en BOM.** Excel på Windows läser en CSV-fil som Windows-1252 om den inte börjar med en byte order mark, så en exporterad samling visade *angöring* som *angÃ¶ring*. Exporten av samlingar och listor börjar nu med en BOM, och Excel läser filen som UTF-8. Innehållet är oförändrat.
- **Importmallen har samma rättning**, så att exempelraden visas rätt när mallen öppnas i Excel. Importen tar som förut emot filer både med och utan BOM.

### Drift
- Ingen migrering och inga nya miljövariabler.

## ng-v0.9.0 – 2026-12-07

Personliga API-nycklar ger MCP-servern dina egna rättigheter. En nyckel läser det du får läsa som inloggad, och en nyckel med skrivrätt sparar begrepp och nya versioner i ditt namn, märkta som AI-genererade.

### Innehåll
- **Personliga API-nycklar på profilsidan.** Under Min profil skapar du nycklar för dina egna verktyg, till exempel en AI-assistent. Nyckeln visas en enda gång, tillsammans med ett färdigt kommando för Claude Code. Efteråt syns namnet, de första tecknen, vad nyckeln får göra och när den senast användes. Du kan ha tio nycklar samtidigt och återkalla var och en för sig.
- **MCP läser som nyckelns ägare.** Med `Authorization: Bearer kp_…` ser verktygen även organisationsinterna samlingar där ägaren är medlem och ägarens privata sandlådor. Varje samling anger sin synlighet (`visibility`). Rättigheterna läses av vid varje anrop, så ett avslutat medlemskap eller en återkallad nyckel gäller direkt. Utan nyckel fungerar allt som förut.
- **En nyckel med skrivrätt sparar över MCP.** Den som kryssar i *Nyckeln får också skriva* när nyckeln skapas får tre verktyg till: `create_concept` skapar ett begrepp, `revise_concept` sparar en ny version och `synthesize_concept` sparar en version som väger samman flera versioner och antecknar varje källa i historiken. Källorna kan vara versioner av andra begrepp som läsaren får se, till exempel samma term i en annan samling. Nyckeln skriver bara där ägaren får redigera på sajten; låsta och arkiverade samlingar tar inte emot något.
- **Ägaren är upphovsperson, och versionen märks som skriven av en modell.** Proveniensen är `{"kind": "llm", "model": …, "via": "mcp"}` med modellen som klienten uppger, så versionen visas som *AI-genererad* med modellnamn på begreppssidan, i historiken och i versionslistan.
- **Inget skrivs över.** Varje skrivning blir en ny version. En revision eller syntes utgår från den version som lästes (`version_id` i `get_concept`) och nekas om någon annan har sparat sedan dess. Nya versioner är utkast om inget annat anges, och en ändring kräver en motivering som visas i historiken.
- **Verktygen anger om de läser eller skriver** (`readOnlyHint`), så att klienten kan fråga sin användare före en skrivning. `get_concept_history` anger varje versions proveniens.
- **En okänd eller återkallad nyckel nekas med 401** i stället för att läsas som anonym. Byte eller återställning av lösenord, byte av e-postadress och avstängning av kontot återkallar alla kontots nycklar tillsammans med sessionerna. Superadmin-konton har inga nycklar.
- **Visningsnamnet kan ändras på profilsidan**, under Offentlig presentation.
- **Manualen** beskriver nycklarna och skrivningen över MCP, på svenska och engelska. README, arkitektur och vision säger samma sak.

### Drift
- **Ny tabell `api_keys`** skapas vid start. Migrering 020 lägger till kolumnen `scope` där tabellen redan finns och gör ingenting annars. Inga nya miljövariabler.
- **Nycklarna gäller bara `/mcp`**, inte REST-API:t, och lagras som SHA-256-hash.
- **`server/scripts/ops.py` har åtgärderna `create-org` och `add-member`:** en godkänd organisation utan ägare, för den som redan äger en annan organisation, och ett befintligt konto in i en organisation som medlem eller gäst, utan mejl och utan länk.

## ng-v0.8.6 – 2026-11-21

MCP-verktygen hanterar båda språken: sökträffar och begrepp visar sina översättningar, och sökningen kan begränsas till ett språk. Begreppssidan namnger inte längre begrepp i samlingar som läsaren inte får se.

### Innehåll
- **Sökträffar över MCP anger sina översättningar.** Ett begrepp på svenska och dess motsvarighet på engelska är två begrepp som är länkade som översättningar. `search_concepts` anger nu för varje träff vad begreppet heter på det andra språket. En term som finns flera gånger i en samling med olika betydelser går därmed att skilja åt: *Hållplatsområde* finns tre gånger i Kollektivtrafikordboken, som *Stop cluster*, *Place* och *Stop area*.
- **`search_concepts` kan begränsas till ett språk** med parametern `language` (`sv` eller `en`), samma filter som sajtens sökning använder.
- **`get_concept` ger översättningarna med definition**, samling och länk, så att definitionerna på de två språken kan jämföras i ett anrop. Relationerna anger vilket språk begreppet i andra änden är skrivet på.
- **MCP-serverns instruktioner beskriver språkmodellen** och hur ett begrepp harmoniseras mellan språk och samlingar: sök termen, följ översättningen, och följ dess relationer eller sök dess term i målsamlingen.
- **Manualen** beskriver språkstödet i MCP-verktygen, på svenska och engelska.

### Rättat
- **Begreppssidan namnger inte begrepp som läsaren inte får se.** `GET /api/v1/concepts/{id}` listade relationer och översättningar utan att pröva om läsaren får se begreppet i andra änden. Ett publikt begrepp med en relation till ett begrepp i en organisationsintern samling visade därför det begreppets benämning, id och samling för alla. Definitionen visades inte. Nu följer relationerna och översättningarna samma synlighetsregel som begreppen själva: organisationens medlemmar ser dem, övriga inte. MCP-verktygen har hela tiden filtrerat så.
- **Översättningarna läses på ett ställe.** `graph.translations_of` i `server/app/graph.py` läser översättningslänkarna för både sajtens API och MCP-verktygen, och språkfiltret ligger i `server/app/search.py`, så att de inte kan glida isär.

### Drift
- Ingen migrering och inga nya miljövariabler.

## ng-v0.8.5 – 2026-11-20

Länkarna i definitionerna leder rätt även för den som läser Kollepedia över MCP, och sökningen gör ingen skillnad på stora och små Å, Ä och Ö.

### Rättat
- **MCP-verktygen `get_concept` och `get_concept_history` följer länkarna i definitionerna.** Importerade definitioner länkar med prototypens id:n. Sajten har hela tiden översatt dem till rätt begrepp, men MCP-verktygen svarade "finns inte" – i praktiken för varje länk i en definition i de publika samlingarna. Nu ger de samma begrepp som sajten, under begreppets riktiga id.
- **Uppslaget är definierat på ett ställe.** `graph.find_concept` i `server/app/graph.py` översätter prototypens id:n för både sajtens API och MCP-verktygen, så att de inte kan glida isär. Synlighetsregeln är oförändrad: ett gammalt id öppnar aldrig en samling som läsaren inte får se.
- **Sökningen skiljer inte på stora och små Å, Ä och Ö.** En sökning på *ÅTERBETALNING* gav inga träffar medan *återbetalning* gav en, eftersom databasen bara jämställde stora och små bokstäver inom A–Z. Nu ger sökfältet på sajten och MCP-verktyget `search_concepts` samma träffar hur sökordet än är skrivet. Detsamma gäller serverns övriga jämförelser som bortser från skiftläge, till exempel sökningen efter användare.
- **Sexton länkar till *fordonspass* i Kollektivtrafikordboken leder rätt.** De pekade på ett id utan begrepp och gav 404 på sajten. Nu leder de till posten *Fordonpass* (engelska *Block*), som är den definitionerna avser.

### Innehåll
- **Manualen** nämner, på svenska och engelska, att sökningen inte skiljer på stora och små bokstäver.

### Drift
- **Migrering 019** (`server/scripts/migrate_019_fordonspass_alias.py`) lägger aliaset för *fordonspass* och körs av sig själv när servercontainern startar. En databas utan posten lämnas orörd.

## ng-v0.8.4 – 2026-11-19

MCP-sökningen ger träffarna i samma ordning som sökfältet på sajten.

### Rättat
- **MCP-verktyget `search_concepts` följer sajtens träffordning.** Verktyget sorterade i bokstavsordning, så att en sökning på *hållplats* gav *Analyszon* överst och begreppet självt kunde hamna utanför svaret. Nu kommer exakt benämning först, sedan benämningar som börjar med sökordet, benämningar som innehåller det och sist träffar enbart i definitionen – i bokstavsordning inom varje grupp.
- **Sökningen är definierad på ett ställe.** `server/app/search.py` avgör vad som träffar och i vilken ordning, för både `GET /api/v1/concepts` (sajtens sökfält och bläddringslista) och MCP-verktyget, så att de inte kan glida isär.
- **Lika benämningar har en bestämd ordning:** det begrepp som lades in först kommer först. Det är den ordning sajten redan gav i praktiken; nu är den uttalad, så sidbläddring varken upprepar eller hoppar över poster.
- **Blanktecken runt sökordet ignoreras** i API:et och i MCP-verktyget, som sökfältet redan gjorde.

### Innehåll
- **Manualen** beskriver träffordningen, på svenska och engelska, och att `search_concepts` ger samma ordning som sökfältet.

### Drift
- **`server/scripts/ops.py` har åtgärden `account`:** ett kontos flaggor, medlemskap, återställningslänkar (utfärdad, använd, ersatt, förfallen), sessioner och de systemmejl som gått till adressen. Adressen maskeras och inget tokenmaterial skrivs ut.
- **Skriptet kan matas in i den körande containern** på standard in (`docker exec -i <container> python - <åtgärd>`), så en ny eller ändrad åtgärd fungerar utan driftsättning.

## ng-v0.8.3 – 2026-11-17

Driftsättningen kan sköta mejlinställningarna, så att ett byte av SMTP-relä är ett byte av hemlighet.

- **Deploy to Staging** och **Deploy to Production** skriver `SMTP_URL`, `EMAIL_ALLOWLIST` och `EMAIL_FROM` i serverns `.env` när motsvarande hemlighet eller variabel finns i repot (`STAGING_…` / `PRODUCTION_…`). Det som inte är satt lämnas orört, så en installation som sköter `.env` för hand påverkas inte.
- **docs/DRIFT.md** beskriver de nya inställningarna och rättar beskrivningen av `EMAIL_ALLOWLIST`: utan värde får ingen mottagare post.
- **CLAUDE.md** beskriver uppdelningen mellan arbetsrepot och det publika repot: vad en release publicerar och vad som stannar.

## ng-v0.8.2 – 2026-11-13

Kontaktvägar utan mejladress: ingen personlig adress i källkoden, dokumentationen eller på sajten.

- **Prissidan** länkar till Linderå Groups kontaktformulär i stället för en mejladress (”Kontakta oss”, ”Begär offert”, ”Hör av dig”).
- **SECURITY.md** hänvisar till GitHubs privata sårbarhetsrapportering.
- **Vakt mot adresser:** `.github/scripts/check_public_tree.py` godkänner bara exempeladresser och en uttrycklig lista roll- och tjänsteadresser. Den körs i CI på varje push och på publiceringsträdet innan något når det publika repot.

## ng-v0.8.1 – 2026-11-10

Typografifix: svenska texter på sajten använder tankstreck (–), engelska behåller det långa strecket (—).

- **Språkneutral markup följer språket.** Sidtitlar (`… – Kollepedia NG`), avgränsare i aktivitetsflöden och historiken, tomma tabellceller och citatraden hämtar strecket ur den nya ordboksnyckeln `typo.dash` i stället för ett inskrivet tecken.
- **Svenska texter rättade:** utkastmejlet till författare, mailto-ämnena på prissidan, serverns svenska meddelanden (robotkontrollen, för många förfrågningar, importrapporten, mallens exempelrad, godkännandemejlet).
- **Engelska meningsstreck** som var kortstreck är nu långa streck; intervall (`a–z`, `{from}–{to}`) behålls.
- **Vakttest** (`typography.guard.test.ts`) stoppar nya långa streck i svensk text, streck längre än ett långt streck i båda språken, och inskrivna långa streck i språkneutral kod.

## ng-v0.8.0 – 2026-11-10

Städad och härdad inför att källkoden görs publik: svensk dokumentation utan interna anteckningar, ofärdig funktionalitet avstängd, säkerhetsgranskning åtgärdad och miljöspecifik konfiguration flyttad ur repot.

### Innehåll
- **Om Kollepedia** (tidigare "Om projektet") berättar historien från wikin i KOMIMP-projektet 2007 – byggd av Transportidé AB med Mats Börjesson som drivande kraft, borta från nätet omkring 2012 – till dagens plattform, och pekar på samlingen *Kollepedia* med de 225 artiklar som räddats ur Wayback Machine.
- **AI-stödet är avstängt tills det är klart.** Funktionsflaggan `FEATURE_AI` (standard av) styr både servern, som svarar 404 `feature_disabled` på `/ai/*` och `/prompts`, och webben, som döljer Harmonisera, AI-inställningarna, importens AI-flik och manualens AI-avsnitt. Prissidan markerar AI-funktionerna som kommande. `GET /api/v1/features` visar flaggornas läge.
- **Manualen stämmer med produkten:** lösenord minst 12 tecken, fastställd är en stämpel och ingen status, e-post skickas på riktigt från no-reply@kollepedia.se, MCP-avsnittet beskriver den publika ändpunkten `https://kollepedia.se/mcp` med dess fem läsverktyg. Det interna acceptanstestprotokollet är borttaget ur appen.
- **Sidfotens länk** går till rätt GitHub-organisation.

### Säkerhet
- Markdownlänkar accepterar bara http(s), mailto, relativa adresser och ankare – `javascript:`- och `data:`-länkar renderas som text (lagrad XSS).
- Rate limiting och registreringsheuristiken räknas per besökare bakom proxyn (webben läser `X-Forwarded-For` från Traefik, API:et tar det sista värdet) i stället för att alla delade en hink.
- AI-proxyns valfria bas-URL kräver https mot en publik värd (SSRF); AI-anropen kräver skrivrätt.
- Servern vägrar starta utan stark `JWT_SECRET` när `DEV_AUTH` är av, och `DEV_AUTH` är av som standard. Förnyelsekakan är `Secure` i drift; lösenords- och e-postbyte loggar ut övriga sessioner.
- Säkerhetsheaders (HSTS, nosniff, frameDeny, Referrer-Policy, Permissions-Policy) via Traefik och Content-Security-Policy via SvelteKit; containrarna kör med `no-new-privileges`.
- Importen avbryter inläsningen vid radtaket, kontrollerar filtyp på innehåll, parsar XML med `defusedxml` och attribuerar bara rader till importören eller oanspråkade profiler. Fritextfält har maxlängder.
- E-post: utan tillåtelselista skickas ingenting när ett relä är konfigurerat; inga personadresser som standardvärden.
- Uppdaterade beroenden med kända sårbarheter (pyjwt, mcp, certifi, anyio, cryptography; @sveltejs/kit, devalue, prosemirror-view, markdown-it, cookie).

### Drift
- **En compose-fil för alla miljöer:** `docker-compose.deploy.yml` härleder projekt-, container-, volym- och routernamn ur `APP_NAME` och läser `PUBLIC_HOST`/`PUBLIC_ORIGIN` ur `.env`; `docker-compose.alias.yml` lägger till omdirigering från aliasnamn. Inga värdnamn i repot.
- **Deploy-workflowerna** hämtar miljöns adress ur repovariabler (`STAGING_URL`, `PRODUCTION_URL`, valfria `*_ALIAS_RULE`), skriver identiteten in i serverns `.env` före varje deploy, synkar inte interna kataloger och har `permissions: contents: read`.
- **Dokumentationen är på svenska** och beskriver nuläget: `docs/VISION.md`, `docs/ARKITEKTUR.md`, `docs/TIDSMASKINEN.md`, `docs/DRIFT.md`, nya README, CONTRIBUTING, SECURITY och CLAUDE.md. Linderå Groups egna driftdetaljer ligger utanför publiceringsträdet. `.env.example` följer med till det publika repot.
- **Publika repot** börjar om med en ren historik från den här releasen.

## ng-v0.7.0 – 2026-11-09

### Innehåll
- **Kollepedia NG i skarp drift på [kollepedia.se](https://kollepedia.se), i
  beta.** Första produktionsreleasen: öppen källkod under AGPL-3.0-or-later,
  publik MCP-server på `/mcp`, exportspärr för licensbundet innehåll.
  Taggarna heter `ng-vX.Y.Z` under betan; `v1.0.0` kommer när den är över.
- **Mejlen har riktiga länkar och Kollepedias formspråk.** Verifierings- och
  återställningsbreven bygger absoluta länkar från miljövariabeln
  `PUBLIC_ORIGIN` och skickas som HTML med ordmärke, knapp och länken i
  klartext; textversionen följer med för klienter utan HTML. Tidigare stod
  bara en relativ sökväg i brevet.

### Drift
- **NG ersatte prototypen på kollepedia.se 2026-11-09.** Produktionsdatabasen
  såddes från testmiljön och rensades från sessioner, engångstoken, mejlrader
  och seed-lösenord innan den togs i bruk. `www.kollepedia.se` och
  `kollepedia.linderagroup.com` omdirigerar (301) till `kollepedia.se`.
- **_Deploy to Production_ vägrar** en katalog som saknar `.env` eller
  fortfarande ser ut som prototypen, i stället för att kräva filer som bara
  deployen själv kan lägga dit.

## ng-v0.6.0 – 2026-11-09

### Licens
- **Koden är GNU AGPL-3.0-or-later** (var Apache-2.0). Plattformen är gratis
  för sektorn och organisationer betalar för privata rum, hosting och
  support, så det som ska skyddas är den gemensamma kanonen. AGPL:s
  nätverksklausul gör återgivande till regel för den som hostar en ändrad
  Kollepedia, medan självhosting, API/MCP-integration och
  singel-tenant-erbjudandet är fria. Innehållslicenserna per samling är
  oförändrade. Nya `CONTRIBUTING.md` (DCO, ingen CLA) och `SECURITY.md`.

### Drift
- **MCP, steg 1: läsa och söka publikt.** `/mcp` är en MCP-server över
  Streamable HTTP utan inloggning, monterad i API-servern med samma
  synlighetsregel som en anonym besökare. Fem verktyg: `list_collections`,
  `get_collection`, `search_concepts`, `get_concept`, `get_concept_history`.
  Inga skrivningar; samlingar utan vidarespridningsrätt är sökbara men
  markerade som icke exporterbara. Steg 2, inloggad åtkomst med personliga
  API-nycklar, återstår.
- **Publikt repo.** Utvecklingen sker i ett arbetsrepo; det publika
  `Lindera-Group/kollepedia` får en commit per release med releasenoterna som
  meddelande och samma tagg, efter en hemlighetsskanning av
  publiceringsträdet. Bidrag utifrån kommer som pull requests på det publika
  repot och förs in med upphovspersonen bevarad.
- **E-post till alla med `EMAIL_ALLOWLIST=*`.** Tillåtelselistan för utgående
  mejl hade inget läge för riktiga användare. Det enda värdet `*` öppnar nu
  för alla mottagare; allt annat är fortfarande en hård lista. SMTP-relä
  anges i `SMTP_URL` och avsändare i `EMAIL_FROM`.
- **Produktion blir kollepedia.se.** Alias omdirigeras permanent till den
  kanoniska adressen. Konton som skapas administrativt får en oanvändbar
  slumphash i stället för tomt lösenord – en tom hash är en övertagbar profil.

### Rättat
- **Samtrafikens begreppslista är låst** som de andra referenssamlingarna
  (migrering 018). Låsningen 2026-07-15 tog bara de organisationslösa publika
  samlingarna, och Samtrafikens lista ägs av Samtrafiken, så den stod olåst
  sedan publiceringen 2026-09-15. Direkta ändringar kan nu bara göras av
  Samtrafikens organisationsadministratörer och superadministratörer; alla
  inloggade kan fortfarande föreslå via grenar.
- **Ingen export av samlingar utan vidarespridningsrätt.** En samling vars
  licens säger `redistribution: not_permitted` kan läsas och sökas på sajten
  och i API:et men inte laddas ner som CSV, Markdown, JSON-LD, SKOS eller TBX:
  servern svarar 403 `export_not_permitted`, samlingssidan visar förklaringen
  i stället för exportknappen, och listexporter utelämnar sådana begrepp med
  en notis. Listposter kan inte längre fästa en version från ett annat
  begrepp än det de pekar på (400 `version_mismatch`).

## ng-v0.5.1 – 2026-11-08

### Drift
- **NG tar över repot.** Prototypen lämnar trädet; `server/`, `web/` och
  `docs/` ligger i repots rot. Interna namn tappar "ng": paketen heter
  `kollepedia-server` och `kollepedia-web`, databasfilen `kollepedia.db` och
  lagringsnycklarna i webbläsaren `kollepedia-*`. Produktnamnet Kollepedia NG
  är oförändrat.
- **CI** kör på varje push till `master` och varje pull request.

### Rättat
- **Begreppssidor svarade 500 vid direktladdning.** Webbens runtime-image
  saknade `node_modules`, men adapter-node lämnar paketen under
  `dependencies` (tiptap, yjs) utanför bundlen, så serverrenderingen av
  `/concepts/<id>` föll på `ERR_MODULE_NOT_FOUND`; navigering inne i appen
  fungerade och dolde felet. Imagen installerar nu produktionsberoendena, och
  deploy-workflowen röktestar en begreppssida efter hälsokontrollen.

## ng-v0.5.0 – 2026-11-07

### Innehåll
- **Tre nya samlingar med Transmodel-mappningar**: NOPTIS (174 termer ur
  specifikationerna, delar per gränssnitt), Nordic NeTEx Profile (370 element
  och 937 ER-relationer ur Enturs dokumentation) och SUTI (256 begrepp ur
  SUTI-dokumentationen). 123 NOPTIS- och 346 NeTEx-mappningar till Transmodel
  granskade och tillämpade.
- **Samtrafikens begreppslista publicerad med tillstånd**: öppen att läsa med
  `edit_policy=org`, licensetikett "publicerad med tillstånd, ingen
  vidaredistribution" samt maskinläsbara rättighetsfält.
- **Inkrementell import** av samlingar i en befintlig databas utan att tömma
  den.
- **Skyltfönstret pseudonymiserat**: demonstrationssamlingen använder fiktiva
  aktörer och märks "alla aktörer är fiktiva".

### Drift
- **Migreringar körs vid containerstart** (`scripts/run_migrations.py`,
  tabellen `schema_migrations`); en fallerande migrering håller containern
  ohälsosam.
- **Migrering 017**: organisationsägda samlingar får `edit_policy=org`.
- **API-dokumentation under `/api/v1`**: `/api/v1/openapi.json`,
  `/api/v1/docs` och `/api/v1/redoc` passerar SvelteKit-proxyn.
- **Versionssträngarna samordnade** till 0.5.0 i server och webb.

## ng-v0.4.0 – 2026-08-13

### Säkerhet
- **Personliga aktiveringslänkar**: superadmin skapar en engångslänk (giltig
  30 dagar) per importerad upphovsperson; anspråk utan länk går till manuell
  granskning innan kontot får skrivrätt.
- **Listgrinden täppt**: konton som väntar på granskning kan inte skapa
  listor eller listposter.
- **429-fix**: rate-limit-prefixet `/auth` matchade även `/authors`.
- **Lösenordskrav höjt till 12 tecken** för nya lösenord.

### Funktioner
- **Rollanpassad manual** med Administration-avsnitt bara för superadmins.
- **Författarlänkar överallt** (i historiken, versionstabellen, jämförelsen
  och förslagen).
- **Verktygsrad på samlingssidan**: Redigera/Exportera/Importera/Skrivskydda.
- `/activate` visar bara det relevanta formuläret.

## ng-v0.3.0 – 2026-07-15

Första taggade NG-releasen; etablerar `ng-v*`-taggserien skild från
prototypens `v0.x`.

- **design-guard.mjs** i nolltoleransläge (pre-commit + vitest + CI): inga
  hårdkodade CSS-värden, primitiver, designmanual och tre teman i synk.
- **Nivå 3-harness** (`tests/design/`): rytmkontrakt, axe-core WCAG A/AA per
  sida × tre teman, visuell regression.
- **Designkontrakt v1.1**: Crimson Pro i höjd läsyteskala, logotypsnitt,
  sidrubriker under logotypen.
- **Begreppskort, sökflöde, jämförelsevy och CollectionBadge** enligt
  kontraktet.
