import { useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { api } from '../api/client';
import { useAuth } from '../store/auth';

export type WSEvent = {
  event: string;
  data: any;
  timestamp?: string;
};

function getWebSocketUrl(token: string): string {
  const envApi = import.meta.env.VITE_API_URL;

  // 1. If explicit absolute API URL is configured (e.g. https://repohub-api.onrender.com or https://repohub-api.onrender.com/api/v1)
  if (envApi && (envApi.startsWith('http://') || envApi.startsWith('https://'))) {
    const wsBase = envApi.replace(/^http/, 'ws').replace(/\/+$/, '');
    if (wsBase.endsWith('/api/v1')) {
      return `${wsBase}/ws?token=${encodeURIComponent(token)}`;
    }
    return `${wsBase}/api/v1/ws?token=${encodeURIComponent(token)}`;
  }

  // 2. Browser window fallback
  if (typeof window !== 'undefined') {
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const hostname = window.location.hostname;

    // In local dev with Vite on port 5173 without proxy, default directly to backend port 8000
    if (window.location.port === '5173' || hostname === 'localhost' || hostname === '127.0.0.1') {
      return `${protocol}//${hostname}:8000/api/v1/ws?token=${encodeURIComponent(token)}`;
    }

    // Auto-detect Render deployment
    if (hostname.endsWith('.onrender.com')) {
      const apiHost = hostname.replace(/-web(?=\.onrender\.com$)/, '-api');
      return `wss://${apiHost}/api/v1/ws?token=${encodeURIComponent(token)}`;
    }

    const host = window.location.host;
    return `${protocol}//${host}/api/v1/ws?token=${encodeURIComponent(token)}`;
  }

  return `ws://localhost:8000/api/v1/ws?token=${encodeURIComponent(token)}`;
}

function isJwtExpired(token: string): boolean {
  try {
    const parts = token.split('.');
    if (parts.length !== 3) return false;
    const base64 = parts[1].replace(/-/g, '+').replace(/_/g, '/');
    const payload = JSON.parse(atob(base64));
    if (typeof payload.exp === 'number') {
      return payload.exp * 1000 <= Date.now() + 5000;
    }
  } catch {
    // Ignore malformed token
  }
  return false;
}

export function useWebSocket() {
  const token = useAuth(s => s.accessToken);
  const [isConnected, setIsConnected] = useState(false);
  const [lastEvent, setLastEvent] = useState<WSEvent | null>(null);

  const wsRef = useRef<WebSocket | null>(null);
  const reconnectTimeoutRef = useRef<number | null>(null);
  const retryCountRef = useRef<number>(0);
  const isUnloadedRef = useRef<boolean>(false);
  const refreshInFlightRef = useRef<Promise<boolean> | null>(null);

  useEffect(() => {
    if (!token) {
      if (wsRef.current) {
        wsRef.current.close();
      }
      setIsConnected(false);
      return;
    }

    isUnloadedRef.current = false;
    let disposed = false;

    async function refreshTokenIfNeeded(force = false): Promise<string | null> {
      const currentAccess = useAuth.getState().accessToken;
      if (!currentAccess) return null;
      if (!force && !isJwtExpired(currentAccess)) {
        return currentAccess;
      }

      const refreshToken = useAuth.getState().refreshToken;
      if (!refreshToken) return null;

      if (!refreshInFlightRef.current) {
        refreshInFlightRef.current = axios
          .post(`${api.defaults.baseURL}/auth/refresh`, { refresh_token: refreshToken })
          .then(({ data }) => {
            useAuth.getState().setTokens(data.access_token, data.refresh_token);
            return true;
          })
          .catch(() => {
            return false;
          })
          .finally(() => {
            refreshInFlightRef.current = null;
          });
      }

      const ok = await refreshInFlightRef.current;
      return ok ? useAuth.getState().accessToken : null;
    }

    async function connect(forceRefresh = false) {
      if (disposed || isUnloadedRef.current) return;
      if (
        wsRef.current &&
        (wsRef.current.readyState === WebSocket.OPEN || wsRef.current.readyState === WebSocket.CONNECTING)
      ) {
        return;
      }

      const activeToken = await refreshTokenIfNeeded(forceRefresh);
      if (!activeToken || disposed || isUnloadedRef.current) return;
      if (activeToken !== token) {
        // Store update will re-run useEffect with the fresh token
        return;
      }

      try {
        const ws = new WebSocket(getWebSocketUrl(activeToken));
        wsRef.current = ws;

        ws.onopen = () => {
          setIsConnected(true);
          retryCountRef.current = 0;
          const pingInterval = window.setInterval(() => {
            if (ws.readyState === WebSocket.OPEN) {
              ws.send('ping');
            }
          }, 20000);
          (ws as any)._pingInterval = pingInterval;
        };

        ws.onmessage = (event) => {
          if (event.data === 'pong') return;
          try {
            const parsed: WSEvent = JSON.parse(event.data);
            setLastEvent(parsed);
          } catch {
            // Non-JSON message
          }
        };

        ws.onclose = (event) => {
          setIsConnected(false);
          if ((ws as any)._pingInterval) {
            clearInterval((ws as any)._pingInterval);
          }
          if (wsRef.current === ws) {
            wsRef.current = null;
          }
          if (!disposed && !isUnloadedRef.current && useAuth.getState().accessToken) {
            retryCountRef.current += 1;
            const delay = Math.min(15000, 1000 * Math.pow(1.5, Math.min(retryCountRef.current, 8)));
            const needsRefresh = event.code === 1008 || isJwtExpired(activeToken);
            reconnectTimeoutRef.current = window.setTimeout(() => {
              connect(needsRefresh);
            }, delay);
          }
        };

        ws.onerror = () => {
          try {
            ws.close();
          } catch {
            // ignore
          }
        };
      } catch {
        setIsConnected(false);
      }
    }

    // Only close on actual page unload / BFCache hide, NOT on tab switches
    const handlePageHide = () => {
      isUnloadedRef.current = true;
      if (reconnectTimeoutRef.current) {
        clearTimeout(reconnectTimeoutRef.current);
      }
      if (wsRef.current) {
        try {
          wsRef.current.close(1000, 'Page hide');
        } catch {
          // ignore
        }
      }
    };

    const handlePageShow = () => {
      isUnloadedRef.current = false;
      connect();
    };

    const handleVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        isUnloadedRef.current = false;
        connect();
      }
    };

    window.addEventListener('pagehide', handlePageHide);
    window.addEventListener('pageshow', handlePageShow);
    document.addEventListener('visibilitychange', handleVisibilityChange);

    connect();

    return () => {
      disposed = true;
      window.removeEventListener('pagehide', handlePageHide);
      window.removeEventListener('pageshow', handlePageShow);
      document.removeEventListener('visibilitychange', handleVisibilityChange);

      if (reconnectTimeoutRef.current) {
        clearTimeout(reconnectTimeoutRef.current);
      }
      if (wsRef.current) {
        if ((wsRef.current as any)._pingInterval) {
          clearInterval((wsRef.current as any)._pingInterval);
        }
        try {
          wsRef.current.close();
        } catch {
          // ignore
        }
        wsRef.current = null;
      }
    };
  }, [token]);

  return { isConnected, lastEvent };
}
