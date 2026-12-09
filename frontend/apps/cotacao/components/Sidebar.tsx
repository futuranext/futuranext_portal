import React from 'react'
import { Settings } from 'lucide-react'
import { useLocation, Link } from 'wouter'
import { useAuth } from '../contexts/AuthContext'
import { LayoutDashboard, MessageSquare, FileText, HelpCircle, LogOut, Shield, User, CalendarClock, ArrowLeft, Send } from 'lucide-react'

const navItems = [
  { path: '/dashboard', label: 'Dashboard', icon: LayoutDashboard },
  { path: '/conversations', label: 'Conversas', icon: MessageSquare },
  { path: '/quotations', label: 'Cotações', icon: FileText },
  { path: '/rules', label: 'Regras SwissRe', icon: Settings },
  { path: '/delivery', label: 'Envio da cotação', icon: Send },
  { path: '/faq', label: 'FAQ / Temas', icon: HelpCircle },
  { path: '/bot-schedule', label: 'Horário do Bot', icon: CalendarClock },
]

export default function Sidebar() {
  const [location] = useLocation()
  const { user, tenantName, logout } = useAuth()

  return (
    <aside className="w-64 bg-slate-900 text-white min-h-screen flex flex-col">
      <div className="p-6 border-b border-slate-700">
        <div className="flex items-center gap-3">
          <div className="w-10 h-10 bg-primary-500 text-slate-900 rounded-lg flex items-center justify-center text-lg font-extrabold font-display" aria-hidden="true">
            ES
          </div>
          <div className="min-w-0">
            <h1 className="text-lg font-bold leading-tight truncate">{tenantName || 'Equinos Seguros'}</h1>
            <p className="text-xs text-slate-300 truncate">Cotações · Futura<span className="text-primary-400 font-semibold">Next</span></p>
          </div>
        </div>
      </div>

      <nav className="flex-1 p-4 space-y-1">
        {navItems.map((item) => {
          const isActive = location === item.path || location.startsWith(item.path + '/')
          const Icon = item.icon
          return (
            <Link key={item.path} href={item.path}>
              <div
                className={`flex items-center gap-3 px-4 py-3 rounded-lg cursor-pointer transition-all ${
                  isActive
                    ? 'bg-primary-100 text-primary-800 font-semibold'
                    : 'text-slate-300 hover:bg-slate-800 hover:text-white'
                }`}
              >
                <Icon size={20} />
                <span className="font-medium">{item.label}</span>
              </div>
            </Link>
          )
        })}
      </nav>

      <div className="px-4 pb-2">
        <a href="/portal/produtos" className="flex items-center gap-2 px-4 py-2 text-sm text-slate-400 hover:text-white hover:bg-slate-800 rounded-lg transition-all">
          <ArrowLeft size={16} />
          <span>Voltar ao portal FuturaNext</span>
        </a>
      </div>

      <div className="p-4 border-t border-slate-700">
        <div className="flex items-center gap-3 mb-3 px-2">
          <div className="w-8 h-8 bg-slate-600 rounded-full flex items-center justify-center">
            <User size={16} />
          </div>
          <div className="flex-1 min-w-0">
            <p className="text-sm font-medium truncate">{user?.name || 'Agente'}</p>
            <p className="text-xs text-slate-400 truncate">{user?.email}</p>
          </div>
          {user?.role === 'admin' && <Shield size={14} className="text-yellow-400 flex-shrink-0" aria-label="Administrador da empresa" />}
        </div>
        <button
          onClick={logout}
          className="flex items-center gap-2 w-full px-4 py-2 text-sm text-slate-400 hover:text-red-400 hover:bg-slate-800 rounded-lg transition-all"
        >
          <LogOut size={16} />
          <span>Sair</span>
        </button>
      </div>
    </aside>
  )
}
