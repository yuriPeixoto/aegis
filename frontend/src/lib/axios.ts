import axios from 'axios'
import { endSessionAndGoToLogin, getToken } from './session'

const HTTP_UNAUTHORIZED = 401

export const api = axios.create({
  baseURL: '/v1',
})

// Attach JWT token from localStorage on every request
api.interceptors.request.use((config) => {
  const token = getToken()
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

// On 401 the session is over: back to login, then to the page the user was on.
// A failed login attempt is a 401 too, and must stay on the form to show the error.
api.interceptors.response.use(
  (res) => res,
  (error) => {
    const isLoginAttempt = error.config?.url === '/auth/login'
    if (error.response?.status === HTTP_UNAUTHORIZED && !isLoginAttempt) {
      endSessionAndGoToLogin()
    }
    return Promise.reject(error)
  },
)

/**
 * fetch() with the session token, for the few calls that need a raw Response
 * (blobs for images and downloads). A 401 ends the session like an axios call.
 */
export async function authorizedFetch(url: string): Promise<Response> {
  const token = getToken()
  const response = await fetch(url, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  })
  if (response.status === HTTP_UNAUTHORIZED) {
    endSessionAndGoToLogin()
  }
  return response
}
