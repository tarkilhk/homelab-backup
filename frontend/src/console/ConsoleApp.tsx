import type { RouteObject } from 'react-router-dom'
import { ConsoleLayout } from './ConsoleShell'
import ServicesPage from './ServicesPage'
import ServiceDetailPage from './ServiceDetailPage'
import ErrorPage from '../pages/ErrorPage'
import NotFoundPage from '../pages/NotFound'

export function getConsoleRoutes(): RouteObject[] {
  return [
    {
      path: '/',
      element: <ConsoleLayout />,
      errorElement: <ErrorPage />,
      children: [
        { index: true, element: <ServicesPage /> },
        { path: 'services/:serviceId', element: <ServiceDetailPage /> },
        { path: '*', element: <NotFoundPage /> },
      ],
    },
  ]
}
