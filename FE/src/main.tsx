import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryCache, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { RouterProvider } from 'react-router/dom'
import { Toaster } from 'sonner'
import './index.css'
import '@/lib/api'
import { isUnauthorized } from '@/lib/api'
import { initTheme } from '@/lib/theme'
import { router } from './router'
import { meQueryKey } from '@/client/@tanstack/react-query.gen'

initTheme()

const queryClient: QueryClient = new QueryClient({
  queryCache: new QueryCache({
    // Any 401 on a staff query means the session is gone: reset `me` (drops its cached data) so RequireStaff sends us to /login.
    onError: (error, query) => {
      if (isUnauthorized(error) && query.queryKey[0] && (query.queryKey[0] as { _id?: string })._id !== 'me') {
        void queryClient.resetQueries({ queryKey: meQueryKey() })
      }
    },
  }),
})

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
      <Toaster position="bottom-center" duration={4000} />
    </QueryClientProvider>
  </StrictMode>,
)
