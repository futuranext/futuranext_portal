import React, { createContext, useContext } from 'react'
import type { ReactNode } from 'react'
import { auth } from '../../../js/client.js'

// A conta é a da FuturaNext (login, MFA e perfil na empresa). O antigo papel "admin" do portal
// Equinos corresponde ao administrador da empresa (cliente_admin) na FuturaNext.
export interface User {
  email: string
  name: string
  role: 'admin' | 'agent'
}

export interface Workspace {
  user: User
  tenantId: string
  tenantName: string
}

interface AuthContextType {
  user: User
  tenantId: string
  tenantName: string
  isAuthenticated: true
  loading: false
  logout: () => Promise<void>
}

const AuthContext = createContext<AuthContextType | undefined>(undefined)

export function AuthProvider({ workspace, children }: { workspace: Workspace; children: ReactNode }) {
  const logout = async () => {
    await auth.signOut({ scope: 'local' })
    location.replace('/login')
  }
  return (
    <AuthContext.Provider value={{ ...workspace, isAuthenticated: true, loading: false, logout }}>
      {children}
    </AuthContext.Provider>
  )
}

export function useAuth() {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth must be inside AuthProvider')
  return ctx
}
