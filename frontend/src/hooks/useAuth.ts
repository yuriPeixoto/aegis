import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { useLocation, useNavigate } from 'react-router-dom'
import { api } from '../lib/axios'
import { LOGIN_PATH, clearToken, getToken, nextPathFromSearch, setToken } from '../lib/session'

export interface User {
  id: number
  email: string
  name: string
  role: string
  is_active: boolean
  is_senior: boolean
  must_change_password: boolean
  avatar: string | null
  last_seen_version: string | null
  created_at: string
}

interface LoginCredentials {
  email: string
  password: string
}

interface LoginResponse {
  access_token: string
  must_change_password: boolean
}

export function useMe() {
  return useQuery<User>({
    queryKey: ['me'],
    queryFn: async () => {
      const { data } = await api.get<User>('/auth/me')
      return data
    },
    retry: false,
    enabled: !!getToken(),
  })
}

export function useLogin() {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const { search } = useLocation()

  return useMutation({
    mutationFn: async (credentials: LoginCredentials) => {
      const { data } = await api.post<LoginResponse>('/auth/login', credentials)
      return data
    },
    onSuccess: (data) => {
      setToken(data.access_token)
      queryClient.invalidateQueries({ queryKey: ['me'] })
      if (data.must_change_password) {
        navigate('/change-password')
      } else {
        navigate(nextPathFromSearch(search), { replace: true })
      }
    },
  })
}

export function useUpdateProfile() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (formData: FormData) => {
      const { data } = await api.patch<User>('/auth/me', formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
      })
      return data
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['me'] })
    },
  })
}

export function useMarkChangelogSeen() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (version: string) => {
      const { data } = await api.post<User>('/auth/me/changelog-seen', { version })
      return data
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['me'] })
    },
  })
}

export function useLogout() {
  const queryClient = useQueryClient()
  const navigate = useNavigate()

  return () => {
    clearToken()
    queryClient.clear()
    navigate(LOGIN_PATH)
  }
}
