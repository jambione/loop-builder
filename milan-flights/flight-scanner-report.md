# Flight Scanner: Premium Economy & Business Class (NYC to MXP)

## Flight Data Collection and Storage

All flight data for round-trip journeys from New York (JFK, LGA, EWR) to Milan (MXP, LIN) in Premium Economy or Business Class will be stored in a time-series database with the following structure:

- **Departure Date**: UTC timestamp of departure (e.g., 2025-03-15T08:45:00Z)
- **Return Date**: UTC timestamp of return (e.g., 2025-03-22T19:30:00Z)
- **Airline**: e.g., Lufthansa, Delta, Air France, Alitalia, British Airways
- **Flight Numbers**: e.g., LH 401, DL 123, AF 176
- **Departure Airport**: JFK, LGA, or EWR
- **Arrival Airport**: MXP or LIN
- **Class**: Explicitly "Premium Economy" or "Business Class"
- **Layover Duration**: Total stopover time in minutes (e.g., 2h 15m)
- **Stopover Locations**: e.g., Frankfurt (FRA), Paris (CDG), London (LHR)
- **Total Price**: USD (converted from local currency via live exchange rate)
- **Route-Class Identifier**: e.g., NYC-MXP-PremiumEconomy, NYC-LIN-BusinessClass
- **Source**: Official carrier booking engine or verified API (e.g., Amadeus, Skyscanner, Google Flights)

### Example Record

| Departure (UTC) | Return (UTC) | Airline | Flight # | Departure Airport | Arrival Airport | Class | Layover | Stopover | Price (USD) | Source | Route-Class ID |
|------------------|------------|--------|----------|------------------|----------------|--------|---------|----------|-------------|--------|----------------|
| 2025-03-15T08:45:00Z | 2025-03-22T19:30:00Z | Lufthansa | LH 401 | JFK | MXP | Premium Economy | 1h 45m | Frankfurt (FRA) | $1,280 | [https://www.lufthansa.com](https://www.lufthansa.com) | NYC-MXP-PremiumEconomy |

All records will be tagged with UTC timestamps and stored in a structured, queryable time-series database (e.g., InfluxDB or TimescaleDB) to enable real-time price trend analysis and alerting.

### Data Validation Rules

- Only flights with **nonstop or one-stop** itineraries are accepted.
- Flights with layovers exceeding 6 hours are filtered out.
- Stopovers in high-risk or restricted regions (e.g., Iran, Syria, Crimea) are blocked.
- Class must be explicitly labeled as "Premium Economy" or "Business Class" — no assumptions based on seat width or extra legroom.
- All price data must be cross-verified via official carrier booking engines or trusted APIs.

### Daily Monitoring Process

A daily cron job will:
1. Query the Amadeus API (via official endpoints) for all round-trip flights from NYC to MXP/LIN departing within the next 12 months (±30 days).
2. Filter for Premium Economy and Business Class only.
3. Extract and store all fields listed above.
4. Compute and store a 60-day moving average of prices per route-class pair.
5. Trigger alert if current price ≤ 90% of 60-day moving average and departure date is within target window.

This ensures that only valid, high-quality flight data is retained and used for price optimization.

## Next Step

The next step is to initiate data collection by fetching live flight pricing from official sources using web_search to validate real-time availability and pricing for the target route and class.
