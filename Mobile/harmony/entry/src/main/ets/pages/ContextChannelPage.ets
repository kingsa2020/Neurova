/**
 * ContextChannelPage - 上下文消息页（H-19 能力边界）
 *
 * 后端 /v1/context 只提供构建/统计/注入，无消息列表 CRUD 端点；
 * 页面保留入口并明示能力边界，不再调用不存在的 API 或展示必失败按钮。
 * ContextChannelViewHelper 保留供视图格式化与单测使用。
 */

import { TopNavMenu } from '../components/glass';
import { Router } from '../routing/Router';
import { StyleManager } from '../libs/style/StyleManager';
import { ContextRole } from '../libs/types';

export class ContextChannelViewHelper {
  /**
   * 获取消息 role 对应的颜色 token 名
   * 映射：system→text_secondary，user→primary，assistant→success，tool→warning
   * @param role 上下文消息角色
   * @return StyleManager 颜色 token 名
   */
  static getRoleColor(role: ContextRole): string {
    if (role === 'system') return 'text_secondary';
    if (role === 'user') return 'primary';
    if (role === 'assistant') return 'success';
    return 'warning'; // tool
  }

  /**
   * 获取消息 role 对应的图标 emoji
   * 映射：system→⚙️，user→👤，assistant→🤖，tool→🔧
   * @param role 上下文消息角色
   * @return emoji 字符串
   */
  static getRoleIcon(role: ContextRole): string {
    if (role === 'system') return '⚙️';
    if (role === 'user') return '👤';
    if (role === 'assistant') return '🤖';
    return '🔧'; // tool
  }

  /**
   * 获取消息 role 的中文标签
   * 映射：system→系统，user→用户，assistant→助手，tool→工具
   * @param role 上下文消息角色
   * @return 中文标签字符串
   */
  static getRoleLabel(role: ContextRole): string {
    if (role === 'system') return '系统';
    if (role === 'user') return '用户';
    if (role === 'assistant') return '助手';
    return '工具'; // tool
  }

  /**
   * 格式化 tokens 数量为人类可读字符串
   * 映射：<1024→"N tokens"，<1048576→"X.XK tokens"，>=1048576→"X.XM tokens"
   * @param tokens token 数量
   * @return 格式化后的字符串，保留 1 位小数（K/M 模式）
   */
  static formatTokens(tokens: number): string {
    if (tokens < 1024) {
      return `${tokens} tokens`;
    }
    if (tokens < 1048576) {
      const k = tokens / 1024;
      return `${k.toFixed(1)}K tokens`;
    }
    const m = tokens / 1048576;
    return `${m.toFixed(1)}M tokens`;
  }

  /**
   * 截断内容，超长时截取 maxLen 字符并追加省略号
   * @param content 原始内容
   * @param maxLen 最大字符数，默认 200
   * @return 截断后的内容；未超长则原样返回
   */
  static truncateContent(content: string, maxLen: number = 200): string {
    if (content.length <= maxLen) return content;
    return content.substring(0, maxLen) + '...';
  }
}

@Component
export struct ContextChannelPage {
  private router = Router.getInstance();
  private sm = StyleManager.getInstance();

  build() {
    Column() {
      TopNavMenu({
        title: '上下文消息',
        showBack: true,
        showMenu: false,
        onBack: () => { this.router.back(); }
      })
      Column() {
        Text('能力边界')
          .fontSize(this.sm.getFontSize('subtitle'))
          .fontWeight(FontWeight.Bold)
          .fontColor(this.sm.getColor('text_primary'))
          .margin({ bottom: this.sm.getSpacing('sm') })
        Text('后端暂未提供上下文消息查询/删除接口；上下文由会话管线按任务构建，不在移动端单独管理。')
          .fontSize(this.sm.getFontSize('body'))
          .fontColor(this.sm.getColor('text_secondary'))
          .textAlign(TextAlign.Center)
      }
      .width('100%')
      .layoutWeight(1)
      .justifyContent(FlexAlign.Center)
      .alignItems(HorizontalAlign.Center)
      .padding({ left: this.sm.getSpacing('md'), right: this.sm.getSpacing('md') })
    }
    .width('100%')
    .height('100%')
    .backgroundColor(this.sm.getColor('background'))
  }
}
