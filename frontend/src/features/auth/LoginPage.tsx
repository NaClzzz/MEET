import { zodResolver } from '@hookform/resolvers/zod'
import { useState } from 'react'
import { useForm } from 'react-hook-form'
import { Navigate, useNavigate } from 'react-router'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { useDemoSwitchMutation, useDemoUsersQuery, useLoginMutation } from '@/features/auth/api'
import { useAuthStore } from '@/stores/authStore'
import { type LoginFormValues, loginSchema } from '@/types/auth'

/** 轻量登录页（支持表单登录与演示账号一键进入） */
export function LoginPage() {
  const navigate = useNavigate()
  const token = useAuthStore((s) => s.token)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)

  const demoUsersQuery = useDemoUsersQuery()
  const loginMutation = useLoginMutation()
  const demoSwitchMutation = useDemoSwitchMutation()

  const {
    register,
    handleSubmit,
    formState: { errors },
  } = useForm<LoginFormValues>({
    resolver: zodResolver(loginSchema),
    defaultValues: { username: 'linchuan', password: '' },
  })

  if (token) {
    return <Navigate to="/meetings" replace />
  }

  /** 提交账号密码登录 */
  const onSubmit = async (values: LoginFormValues) => {
    setErrorMsg(null)
    try {
      await loginMutation.mutateAsync(values)
      void navigate('/meetings', { replace: true })
    } catch {
      setErrorMsg('用户名或密码错误')
    }
  }

  /** 一键切换并登录指定演示账号 */
  const handleDemoEnter = async (username: string) => {
    setErrorMsg(null)
    try {
      await demoSwitchMutation.mutateAsync(username)
      void navigate('/meetings', { replace: true })
    } catch {
      setErrorMsg('演示账号登录失败')
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-background p-4">
      <Card className="w-full max-w-sm">
        <CardHeader>
          <CardTitle className="text-lg tracking-wide">MEET</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <form onSubmit={handleSubmit(onSubmit)} className="space-y-3">
            <div className="space-y-1">
              <Input placeholder="用户名" {...register('username')} />
              {errors.username && (
                <p className="text-xs text-destructive">{errors.username.message}</p>
              )}
            </div>
            <div className="space-y-1">
              <Input type="password" placeholder="密码" {...register('password')} />
              {errors.password && (
                <p className="text-xs text-destructive">{errors.password.message}</p>
              )}
            </div>
            {errorMsg && <p className="text-xs text-destructive">{errorMsg}</p>}
            <Button type="submit" className="w-full" disabled={loginMutation.isPending}>
              {loginMutation.isPending ? '登录中...' : '登录'}
            </Button>
          </form>

          {demoUsersQuery.data && demoUsersQuery.data.length > 0 && (
            <div className="border-t pt-3">
              <div className="flex gap-2">
                {demoUsersQuery.data.map((demo) => (
                  <Button
                    key={demo.username}
                    type="button"
                    variant="outline"
                    className="flex-1"
                    disabled={demoSwitchMutation.isPending}
                    onClick={() => handleDemoEnter(demo.username)}
                  >
                    {demo.display_name}
                  </Button>
                ))}
              </div>
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  )
}
