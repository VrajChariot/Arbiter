import { createBrowserRouter } from 'react-router'
import { FixConfirmPage } from '@/features/fix/FixConfirmPage'
import { GuestLinkPage } from '@/features/auth/GuestLinkPage'
import { HomeRedirect } from '@/features/auth/HomeRedirect'
import { LoginPage } from '@/features/auth/LoginPage'
import { NotFoundPage } from '@/features/auth/NotFoundPage'
import { RequireStaff } from '@/features/auth/RequireStaff'
import { BoardPage } from '@/features/board/BoardPage'
import { FieldTaskPage } from '@/features/field/FieldTaskPage'
import { BookingPage } from '@/features/guest/BookingPage'
import { GuestLoginPage } from '@/features/guest/GuestLoginPage'
import { NewRequestPage } from '@/features/guest/NewRequestPage'
import { RequireGuest } from '@/features/guest/RequireGuest'
import { StayPage } from '@/features/guest/StayPage'
import { SupportPage } from '@/features/guest/SupportPage'
import { ThreadPage } from '@/features/guest/ThreadPage'
import { ManagerPage } from '@/features/manager/ManagerPage'
import { TicketPage } from '@/features/ticket/TicketPage'

export const router = createBrowserRouter([
  { path: '/login', element: <LoginPage /> },
  { path: '/g/:token', element: <GuestLinkPage /> },
  { path: '/guest/login', element: <GuestLoginPage /> },
  {
    element: <RequireGuest />,
    children: [
      { path: '/guest', element: <StayPage /> },
      { path: '/guest/booking', element: <BookingPage /> },
      { path: '/guest/support', element: <SupportPage /> },
      { path: '/guest/support/new', element: <NewRequestPage /> },
      { path: '/guest/support/:ticketId', element: <ThreadPage /> },
    ],
  },
  { path: '/f/:token', element: <FieldTaskPage /> },
  { path: '/fix/:token', element: <FixConfirmPage /> },
  {
    element: <RequireStaff roles={['specialist', 'manager']} />,
    children: [
      { path: '/tickets', element: <BoardPage /> },
      { path: '/tickets/:ticketId', element: <TicketPage /> },
    ],
  },
  {
    element: <RequireStaff roles={['manager']} />,
    children: [{ path: '/manager', element: <ManagerPage /> }],
  },
  { path: '/', element: <HomeRedirect /> },
  { path: '*', element: <NotFoundPage /> },
])
