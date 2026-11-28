import { createBrowserRouter } from 'react-router'
import { GuestLinkPage } from '@/features/auth/GuestLinkPage'
import { HomeRedirect } from '@/features/auth/HomeRedirect'
import { LoginPage } from '@/features/auth/LoginPage'
import { RequireStaff } from '@/features/auth/RequireStaff'
import { BoardPage } from '@/features/board/BoardPage'
import { ConsolePage } from '@/features/console/ConsolePage'
import { FieldTaskPage } from '@/features/field/FieldTaskPage'
import { GuestPage } from '@/features/guest/GuestPage'
import { RequireGuest } from '@/features/guest/RequireGuest'
import { ManagerPage } from '@/features/manager/ManagerPage'
import { NotFoundPage } from '@/features/auth/NotFoundPage'

export const router = createBrowserRouter([
  { path: '/login', element: <LoginPage /> },
  { path: '/g/:token', element: <GuestLinkPage /> },
  { element: <RequireGuest />, children: [{ path: '/guest', element: <GuestPage /> }] },
  { path: '/f/:token', element: <FieldTaskPage /> },
  {
    element: <RequireStaff roles={['specialist', 'manager']} />,
    children: [
      { path: '/console', element: <ConsolePage /> },
      { path: '/board', element: <BoardPage /> },
    ],
  },
  {
    element: <RequireStaff roles={['manager']} />,
    children: [{ path: '/manager', element: <ManagerPage /> }],
  },
  { path: '/', element: <HomeRedirect /> },
  { path: '*', element: <NotFoundPage /> },
])
