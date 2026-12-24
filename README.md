# Tariefplatform voor Home Assistant

Laat zien wat stroom en gas **nu** kosten en wat terugleveren opbrengt, voor elk Nederlands
contract: vast, variabel of dynamisch. Stroom en gas mogen verschillen.

> **Vroege versie.** Controleer de prijzen met je contract of energienota voordat je erop vertrouwt.

## Wat heb je nodig

- Home Assistant 2026.10 of nieuwer.
- Alleen bij een dynamisch contract: een Tariefplatform-server. Het adres `https://cloud.ecowe.nl` is
  al ingevuld. Je kunt ook je [eigen server](https://github.com/EcoWe-B-V/tariefplatform) draaien.
  Vast en variabel werken zonder server.

## Installeren

[![Openen in de Marketplace](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=EcoWe-B-V&repository=ha-tariefplatform&category=integration)

1. Koppel je GitHub-account in **Instellingen > Marketplace**, als je dat nog niet hebt gedaan. Dat is
   nodig voor projecten die je zelf toevoegt.
2. Klik op de knop hierboven, of kies in de Marketplace **Toevoegen via link** (*Add from link*) en vul
   `https://github.com/EcoWe-B-V/ha-tariefplatform` in. Installeer **Tariefplatform** en herstart Home
   Assistant als daarom wordt gevraagd.
3. Ga naar **Instellingen > Apparaten en diensten > Integratie toevoegen** en zoek
   **Tariefplatform**.

Gebruik je Home Assistant 2026.10, dan heb je nog geen Marketplace. Installeer dan
[HACS](https://hacs.xyz), kies daar **Aangepaste repositories** en voeg hetzelfde adres toe als
**Integratie**.

Later iets wijzigen, zoals een nieuwe prijs, kan met **Herconfigureren** in het menu van de
integratie. Je gegevens zijn dan al ingevuld.

## Sensoren

| Sensor | Contract |
|---|---|
| Stroomprijs, Gasprijs | Alle |
| Terugleverprijs | Als je teruglevert |
| Gemiddelde, laagste en hoogste stroomprijs vandaag | Dynamisch |
| Start goedkoopste drie uur (vandaag en morgen, zodra bekend) | Dynamisch |
| Verwachte stroomprijs van de eerste nog onbekende dag | Dynamisch |
| Status prijzen, Beursprijs stroom (staat standaard uit) | Dynamisch |

Alle prijzen zijn inclusief btw en energiebelasting, zonder vaste kosten per maand of netbeheer.

**Kosten bijhouden:** kies in **Instellingen > Dashboards > Energie** bij je verbruik *Gebruik een
entiteit met huidige prijs* en selecteer Stroomprijs, Gasprijs of Terugleverprijs.

**Grafiek:** Stroomprijs en Terugleverprijs hebben de attributen `raw_today` en `raw_tomorrow`. De
verwachting staat in `raw_forecast`, met `value`, `low` en `high`.

## Voor batterijen, laadpalen en andere systemen

Andere integraties kunnen de prijzen op twee manieren gebruiken. Beide werken hetzelfde voor vast,
variabel en dynamisch, dus een systeem hoeft je contract niet te kennen.

### 1. De sensor kiezen

De prijslijsten staan in dezelfde vorm als bij Nord Pool: `raw_today` en `raw_tomorrow` met `start`,
`end` en `value`, en `tomorrow_valid`. Kies Stroomprijs als prijssensor in bijvoorbeeld:

- [EV Smart Charging](https://github.com/jonasbkarlsson/ev_smart_charging) (getest met de code die de prijzen leest)
- [Cheapest Energy Hours](https://github.com/TheFes/cheapest-energy-hours) (getest)

### 2. Een actie aanroepen

**`tariefplatform.find_period`** zoekt het beste moment, bijvoorbeeld om te laden:

```yaml
alias: Auto goedkoop laden voor 7 uur
triggers:
  - trigger: state
    entity_id: binary_sensor.auto_aangesloten
    to: "on"
actions:
  - action: tariefplatform.find_period
    data:
      duration: "04:00:00"
      latest: >
        {{ (today_at('07:00') + timedelta(days=(now() >= today_at('07:00')) | int)).isoformat() }}
    response_variable: plan
  - condition: template
    value_template: "{{ plan.found }}"
  - wait_template: "{{ now() >= plan.start | as_datetime }}"
  - action: switch.turn_on
    target: { entity_id: switch.laadpaal }
  - wait_template: "{{ now() >= plan.end | as_datetime }}"
  - action: switch.turn_off
    target: { entity_id: switch.laadpaal }
mode: restart
```

| Veld | Betekenis |
|---|---|
| `duration` | Hoe lang het duurt (verplicht) |
| `earliest`, `latest` | Niet eerder dan, en klaar voor |
| `price` | `consumption` (afnemen) of `feedin` (terugleveren) |
| `prefer` | `lowest` of `highest`. Standaard laagste, bij terugleveren hoogste |
| `consecutive` | `false` als het in delen mag; zie dan `periods` in het antwoord |
| `include_forecast` | Ook naar verwachte prijzen kijken |

Bewaar het plan, zoals hierboven. Vraag je het steeds opnieuw op zonder vaste `earliest`, dan kan het
beste moment verschuiven. Voor een batterij vraag je twee plannen op: `price: consumption` om te laden
en `price: feedin` om te ontladen. De integratie houdt geen rekening met laadverlies en slijtage.

**`tariefplatform.get_prices`** geeft alle prijzen voor systemen die zelf plannen. Per periode krijg je
`price`, `feedin`, `market` en `is_forecast`, en bij een verwachting ook `low` en `high`. Met
`resolution: 30` zijn alle periodes even lang, met `utc: true` staan de tijden in UTC. Heb je meer
stroomcontracten ingesteld, geef dan `config_entry` mee.

<details>
<summary>EMHASS</summary>

```yaml
- action: tariefplatform.get_prices
  data: { resolution: 30, include_forecast: true }
  response_variable: tarief
- action: rest_command.emhass_mpc
  data:
    load_cost: "{{ tarief.prices | map(attribute='price') | list }}"
    prod_price: "{{ tarief.prices | map(attribute='feedin') | list }}"
```

Geef ze in je `rest_command` door als `load_cost_forecast` en `prod_price_forecast`. `resolution` moet
gelijk zijn aan `optimization_time_step` in EMHASS. De eerste periode is het eerste hele half uur.
</details>

<details>
<summary>evcc</summary>

```yaml
tariffs:
  currency: EUR
  grid:
    type: custom
    forecast:
      source: http
      uri: http://homeassistant.local:8123/api/services/tariefplatform/get_prices?return_response
      method: POST
      headers:
        - Authorization: Bearer JOUW_TOKEN
        - Content-Type: application/json
      body: '{"include_forecast": true, "utc": true}'
      jq: >-
        .service_response.prices
        | map({start, end, value: .price, estimate: .is_forecast}) | tostring
```

Maak het token in Home Assistant bij je profiel, onder **Beveiliging**. Voor `feedin` gebruik je
hetzelfde met `value: .feedin`. Het gegevensformaat is gecontroleerd, maar nog niet in evcc zelf getest.
</details>

<details>
<summary>Je eigen integratie (Python)</summary>

```python
answer = await hass.services.async_call(
    "tariefplatform", "get_prices", {"include_forecast": True},
    blocking=True, return_response=True,
)
```

Zet `"after_dependencies": ["tariefplatform"]` in je `manifest.json`. Je hebt geen code uit deze
integratie nodig, dus een update hier breekt jouw integratie niet zolang de velden gelijk blijven.
</details>

## Goed om te weten

- **Energiebelasting:** bij vast en variabel past de integratie je prijs op 1 januari aan het nieuwe
  belastingtarief aan. Dat van 2026 en 2027 is ingebouwd. Verandert je leverancierstarief, vul dat dan
  zelf in.
- **Prijslijsten bij vast en variabel** volgen de klok, ook als je een tariefsensor gebruikt.
- **Dag- en daltarief:** kies als het kan de tariefsensor van je slimme meter (HomeWizard of DSMR).
  Zonder sensor rekent de integratie met de klok en telt een feestdag niet als daltarief.
- **Teruglevering:** vanaf 2027 telt energiebelasting niet meer mee. Tot en met 31 december 2026 geldt
  salderen nog; de Terugleverprijs laat dus de vergoeding zonder saldering zien.
- **Bonusregels:** een jaarmaximum op een zonnebonus wordt niet bijgehouden.
- **Verwachting:** bedoeld om te plannen, niet om kosten te berekenen.
- **Storing:** is de server onbereikbaar, dan blijven de bekende prijzen werken. Daarna worden de
  sensoren niet beschikbaar; er wordt nooit een prijs verzonnen.
- **Privacy:** je contractgegevens blijven in Home Assistant. De server ziet alleen dat er prijzen
  worden opgevraagd.

## Bronnen

Dynamische prijzen komen via de server van Kiesbeter, SlimHuys, energieprijzen-nl en
stroomprijsvoorspeller. De gebruikte bronnen en licenties staan bij elke sensor als bronvermelding.
Dit project is niet verbonden aan deze bronnen of aan energieleveranciers.

## Testen

```bash
pip install -r requirements-test.txt
ruff check .
python -m pytest
```

Hiervoor is Python 3.14 nodig. De testen draaien in een nagebootste Home Assistant, zonder internet en
met verzonnen prijzen. Ze controleren de instelschermen, de prijzen en sensoren, uitval van de server en
de acties voor andere systemen. Op GitHub draaien ze bij elke push, samen met de controles van Home
Assistant (hassfest) en de Marketplace (HACS).

## Licentie

Copyright (C) 2026 Tariefplatform contributors. De code valt onder de
[GNU Affero General Public License versie 3](LICENSE) (AGPL-3.0-only), net als de
[server](https://github.com/EcoWe-B-V/tariefplatform), zonder enige garantie.

Je mag de integratie gebruiken, aanpassen en verspreiden. Geef je een aangepaste versie door of bied
je die via een netwerk aan, dan moet je de gebruikers daarvan ook jouw broncode aanbieden. Voor de
prijzen gelden de voorwaarden van de bronnen.
