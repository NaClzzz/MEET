import { createBrowserRouter, Navigate } from 'react-router'
import { AppLayout } from '@/app/AppLayout'
import { ProtectedRoute } from '@/app/ProtectedRoute'
import { ActionItemsPage } from '@/features/action-items/ActionItemsPage'
import { AssistantPage } from '@/features/assistant/AssistantPage'
import { LoginPage } from '@/features/auth/LoginPage'
import { MeetingsPage } from '@/features/meetings/MeetingsPage'
import { ObservabilityPage } from '@/features/observability/ObservabilityPage'

/** 应用前端路由表 */
export const router = createBrowserRouter([
  {
    path: '/login',
    element: <LoginPage />,
  },
  {
    element: <ProtectedRoute />,
    children: [
      {
        path: '/',
        element: <AppLayout />,
        children: [
          { index: true, element: <Navigate to="/meetings" replace /> },
          { path: 'meetings', element: <MeetingsPage /> },
          { path: 'action-items', element: <ActionItemsPage /> },
          { path: 'assistant', element: <AssistantPage /> },
          { path: 'observability', element: <ObservabilityPage /> },
        ],
      },
    ],
  },
])
