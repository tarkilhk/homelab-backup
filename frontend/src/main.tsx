import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { createBrowserRouter, RouterProvider } from 'react-router-dom'
import { QueryClient, QueryClientProvider, QueryCache, MutationCache } from '@tanstack/react-query'
import { toast } from 'sonner'
import './index.css'
// Routes are centralized in src/routes.tsx
import { initThemeFromStorage } from './lib/theme'
import { ConfirmProvider } from './components/ConfirmProvider'
import { SessionBoundary } from './components/SessionBoundary'
import { getConsoleRoutes } from './console/ConsoleApp'
import { getErrorMessage } from './lib/errors'

initThemeFromStorage()

const router = createBrowserRouter(getConsoleRoutes())

const queryClient = new QueryClient({
  queryCache: new QueryCache({
    onError: (error) => {
      toast.error(getErrorMessage(error))
    },
  }),
  mutationCache: new MutationCache({
    onError: (error) => {
      toast.error(getErrorMessage(error))
    },
  }),
  defaultOptions: {
    queries: {
      retry: false,
    },
    mutations: {
      retry: false,
    },
  },
})

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <SessionBoundary>
        <ConfirmProvider>
          <RouterProvider router={router} />
        </ConfirmProvider>
      </SessionBoundary>
    </QueryClientProvider>
  </StrictMode>,
)
