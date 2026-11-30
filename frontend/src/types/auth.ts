import { z } from 'zod'

/** 当前登录用户信息 */
export interface User {
  id: number
  username: string
  display_name: string
  role: string
  is_active: boolean
  created_at: string
}

/** 演示账号列表项 */
export interface DemoUser {
  username: string
  display_name: string
  role: string
}

/** 登录或切换成功后返回的令牌载荷 */
export interface TokenResponse {
  access_token: string
  token_type: string
  user: User
}

/** 登录表单 Zod 校验规则 */
export const loginSchema = z.object({
  username: z.string().trim().min(1, '请输入用户名'),
  password: z.string().min(1, '请输入密码'),
})

/** 登录表单字段类型 */
export type LoginFormValues = z.infer<typeof loginSchema>
