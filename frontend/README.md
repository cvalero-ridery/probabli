# Frontend

React + Vite + TypeScript dashboard for the prob-connect operations team. Runs on **port 5173** in both beta and production.

## Pages

| Route | Component | Description |
|-------|-----------|-------------|
| `/` | `DashboardPage` | Fleet-wide connectivity heatmap and per-driver forecast grid |
| `/driver/:id` | `DriverProfilePage` | Individual driver forecast heatmap and activity details |
| `/connections` | `ConnectionsPage` | Live driver map (Leaflet) fed by `/api/connections/live` |
| `/push` | `PushPage` | Segment drivers by connectivity probability and send Braze push notifications |

## Live connection status

Drivers on the map show a single operational status derived from MongoDB fields synced by the tracker (`is_active`, `is_approved`, `is_available`, `is_trip`). Logic lives in `src/lib/driverConnectionStatus.ts`.

| Condition | Label | Pin color |
|-----------|-------|-----------|
| `is_active=1`, `is_approved=1`, `is_available=1` | Está esperando viaje | Green |
| `is_active=1`, `is_approved=1`, `is_available=0`, `is_trip` non-empty | Está en viaje | Blue |
| `is_active=0` (or any other combo) | No está conectado | Gray |

If GPS data is stale (>5 min), the pin is **red** regardless of status. Toggle filters on the map to show/hide each category (OR logic — any active filter includes matching drivers).

The same live status (polling every 10s via `useLiveDrivers`) appears on the **Dashboard** driver table and **Driver profile** page.

## Stack

- **React 19** + **TypeScript**
- **Vite 8** — dev server with HMR (beta) and production build
- **TanStack Query** — server state for API data
- **Tailwind CSS 4** — styling
- **Recharts** — probability charts
- **React Leaflet** — live driver map

## API proxy

In beta mode, Vite proxies API calls to the local backend:

```ts
// vite.config.ts
server: {
  proxy: {
    '/api': 'http://localhost:8000',
    '/health': 'http://localhost:8000',
  },
}
```

In production, nginx serves the built static files and proxies `/api` and `/health` to the backend container. The host port is **5173** (mapped to nginx port 80 inside the container).

## Development

Beta environment starts the Vite dev server automatically:

```bash
make start ENV=beta
# → http://localhost:5173
```

Or run the frontend alone (backend must already be running on :8000):

```bash
cd frontend
npm install
npm run dev -- --port 5173
```

## Production build

```bash
cd frontend
npm run build        # output → dist/
npm run preview      # local preview of the production build
```

In production, the Docker image builds `dist/` and serves it via nginx. No separate frontend on port 3000 — **5173 is the only frontend port**.

## Project structure

```
frontend/src/
├── features/
│   ├── dashboard/          Fleet heatmap and date selector
│   ├── driver-profile/     Per-driver forecast view
│   ├── connections/        Live map page
│   └── push-notifications/ Segmentation + Braze send UI
├── components/             Shared UI (heatmap, badges, filters)
├── hooks/                  React Query hooks (usePredictions, usePipeline)
├── services/api.ts         Fetch wrappers for backend endpoints
├── lib/driverConnectionStatus.ts  Live map status logic (waiting / on trip / offline)
└── types/                  TypeScript interfaces
```
