import React from 'react'
import { Router, Route, Switch, Redirect } from 'wouter'
import { useHashLocation } from 'wouter/use-hash-location'
import { AuthProvider } from './contexts/AuthContext'
import type { Workspace } from './contexts/AuthContext'
import Dashboard from './pages/Dashboard'
import Conversations from './pages/Conversations'
import ConversationDetail from './pages/ConversationDetail'
import Quotations from './pages/Quotations'
import FaqManager from './pages/FaqManager'
import SwissReRules from './pages/SwissReRules'
import BotSchedule from './pages/BotSchedule'
import QuotationDelivery from './pages/QuotationDelivery'

// Rotas no fragmento (#/conversations): a página /portal/cotacao-seguros é um arquivo estático no
// Cloudflare Pages, e o login e o MFA já foram conferidos antes de montar o app (main.tsx).
function AppRoutes() {
  return (
    <Router hook={useHashLocation}>
      <Switch>
        <Route path="/dashboard" component={Dashboard} />
        <Route path="/conversations" component={Conversations} />
        <Route path="/conversations/:phone">
          {(params: { phone: string }) => <ConversationDetail phone={decodeURIComponent(params.phone)} />}
        </Route>
        <Route path="/quotations" component={Quotations} />
        <Route path="/faq" component={FaqManager} />
        <Route path="/rules" component={SwissReRules} />
        <Route path="/bot-schedule" component={BotSchedule} />
        <Route path="/delivery" component={QuotationDelivery} />
        <Route>
          <Redirect to="/dashboard" />
        </Route>
      </Switch>
    </Router>
  )
}

export default function App({ workspace }: { workspace: Workspace }) {
  return (
    <AuthProvider workspace={workspace}>
      <AppRoutes />
    </AuthProvider>
  )
}
