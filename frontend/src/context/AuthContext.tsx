import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { api, getStoredToken, setStoredToken } from '../api/client';
import type { AuthModeResponse, RegisterResponse, UserSummary } from '../types/api';

interface AuthContextValue {
  user: UserSummary | null;
  authMode: AuthModeResponse | null;
  loading: boolean;
  login: (identifier: string, password: string) => Promise<UserSummary>;
  register: (
    da: string,
    name: string,
    password: string,
    teacherId?: number | null
  ) => Promise<RegisterResponse>;
  logout: () => Promise<void>;
  refreshUser: () => Promise<UserSummary | null>;
  setUser: (user: UserSummary | null) => void;
}

const AuthContext = createContext<AuthContextValue | undefined>(undefined);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<UserSummary | null>(null);
  const [authMode, setAuthMode] = useState<AuthModeResponse | null>(null);
  const [loading, setLoading] = useState(true);

  const refreshUser = useCallback(async (): Promise<UserSummary | null> => {
    if (!getStoredToken()) {
      setUser(null);
      return null;
    }
    try {
      const me = await api.getMe();
      setUser(me);
      return me;
    } catch {
      setStoredToken(null);
      setUser(null);
      return null;
    }
  }, []);

  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const hasToken = Boolean(getStoredToken());
        const [mode, me] = await Promise.all([
          api.getAuthMode().catch(() => null),
          hasToken ? api.getMe().catch(() => null) : Promise.resolve(null),
        ]);
        if (!active) return;
        if (mode) setAuthMode(mode);
        if (hasToken) {
          setUser(me);
          if (!me) setStoredToken(null);
        }
      } finally {
        if (active) setLoading(false);
      }
    })();
    return () => {
      active = false;
    };
  }, []);

  const login = useCallback(async (identifier: string, password: string) => {
    const res = await api.login(identifier.trim(), password);
    setStoredToken(res.access_token);
    setUser(res.user);
    return res.user;
  }, []);

  const register = useCallback(
    async (
      da: string,
      name: string,
      password: string,
      teacherId?: number | null
    ): Promise<RegisterResponse> => {
      const res = await api.register(da.trim(), name.trim(), password, teacherId ?? null);
      if (!res.pending_approval && res.access_token && res.user) {
        setStoredToken(res.access_token);
        setUser(res.user);
      }
      return res;
    },
    []
  );

  const logout = useCallback(async () => {
    if (getStoredToken()) {
      try {
        await api.logoutUser();
      } catch {
        // Always complete local logout even if the server request fails
      }
    }
    setStoredToken(null);
    setUser(null);
  }, []);

  const value = useMemo(
    () => ({ user, authMode, loading, login, register, logout, refreshUser, setUser }),
    [user, authMode, loading, login, register, logout, refreshUser]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth must be used within AuthProvider');
  }
  return ctx;
}
