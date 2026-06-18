import { BrowserRouter, Routes, Route, NavLink } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { LayoutDashboard, Bell, Moon, Sun, Wifi, Activity, CloudRain } from 'lucide-react'
import { DashboardPage } from './features/dashboard/DashboardPage'
import { DriverProfilePage } from './features/driver-profile/DriverProfilePage'
import { PushPage } from './features/push-notifications/PushPage'
import ConnectionsPage from './features/connections/ConnectionsPage'
import RainMapPage from './features/rain-map/RainMapPage'
import { ThemeProvider, useTheme } from './context/ThemeContext'
import { Button } from './components/ui/button'
import { cn } from './lib/utils'

const queryClient = new QueryClient({ defaultOptions: { queries: { staleTime: 5 * 60 * 1000, retry: 1 } } })

function Sidebar() {
  const { theme, toggleTheme } = useTheme()
  const navItem = (to: string, icon: React.ReactNode, label: string, end = false) => (
    <NavLink to={to} end={end} className={({ isActive }) => cn(
      'flex items-center gap-3 rounded-lg px-3 py-2.5 text-sm font-medium transition-all',
      isActive ? 'bg-primary/10 text-primary' : 'text-muted-foreground hover:bg-accent hover:text-foreground'
    )}>
      {icon}{label}
    </NavLink>
  )
  return (
    <aside className="fixed inset-y-0 left-0 w-[220px] flex flex-col border-r border-border bg-card z-20">
      <div className="flex items-center gap-2.5 px-4 py-5 border-b border-border">
        <div className="w-7 h-7 rounded-md bg-primary flex items-center justify-center">
          <Activity className="w-4 h-4 text-primary-foreground" />
        </div>
        <div>
          <p className="text-sm font-bold leading-none">prob-connect</p>
          <p className="text-xs text-muted-foreground mt-0.5">Conectividad</p>
        </div>
      </div>
      <nav className="flex-1 px-3 py-4 space-y-1">
        {navItem('/', <LayoutDashboard className="w-4 h-4" />, 'Dashboard', true)}
        {navItem('/rain', <CloudRain className="w-4 h-4" />, 'Mapa de lluvia')}
        {navItem('/connections', <Wifi className="w-4 h-4" />, 'Conexiones live')}
        {navItem('/push', <Bell className="w-4 h-4" />, 'Push notifications')}
      </nav>
      <div className="px-3 py-4 border-t border-border">
        <Button variant="ghost" size="sm" onClick={toggleTheme} className="w-full justify-start gap-2">
          {theme === 'dark' ? <Sun className="w-4 h-4" /> : <Moon className="w-4 h-4" />}
          {theme === 'dark' ? 'Light mode' : 'Dark mode'}
        </Button>
      </div>
    </aside>
  )
}

export default function App() {
  return (
    <ThemeProvider>
      <QueryClientProvider client={queryClient}>
        <BrowserRouter>
          <div className="flex min-h-screen bg-background">
            <Sidebar />
            <main className="flex-1 ml-[220px] min-h-screen overflow-auto">
              <Routes>
                <Route path="/" element={<DashboardPage />} />
                <Route path="/driver/:id" element={<DriverProfilePage />} />
                <Route path="/rain" element={<RainMapPage />} />
                <Route path="/push" element={<PushPage />} />
                <Route path="/connections" element={<ConnectionsPage />} />
              </Routes>
            </main>
          </div>
        </BrowserRouter>
      </QueryClientProvider>
    </ThemeProvider>
  )
}
