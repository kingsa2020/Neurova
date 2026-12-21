/**
 * AgentComputerPage - 计算机任务页（H-19 能力边界）
 *
 * 后端 /v1/computer 只提供即时操作与 /status、/doctor，无任务列表/登记端点；
 * 页面保留入口并明示能力边界，不再调用不存在的 API 或展示必失败按钮。
 * AgentComputerViewHelper 保留供视图格式化与单测使用。
 */

import { TopNavMenu } from '../components/glass';
import { Router } from '../routing/Router';
import { StyleManager } from '../libs/style/StyleManager';
import { ScheduleTaskStatus } from '../libs/types';

export class AgentComputerViewHelper {
  /**
   * 获取 action 对应的图标 emoji
   * 映射：click→👆，type→⌨️，scroll→📜，screenshot→📷，其他→❓
   * @param action 动作类型字符串
   * @return emoji 字符串
   */
  static getActionIcon(action: string): string {
    if (action === 'click') return '👆';
    if (action === 'type') return '⌨️';
    if (action === 'scroll') return '📜';
    if (action === 'screenshot') return '📷';
    return '❓';
  }

  /**
   * 获取 action 的中文标签
   * 映射：click→点击，type→输入，scroll→滚动，screenshot→截图，其他→未知
   * @param action 动作类型字符串
   * @return 中文标签字符串
   */
  static getActionLabel(action: string): string {
    if (action === 'click') return '点击';
    if (action === 'type') return '输入';
    if (action === 'scroll') return '滚动';
    if (action === 'screenshot') return '截图';
    return '未知';
  }

  /**
   * 获取计算机任务 status 对应的颜色 token 名
   * 映射：pending→warning，running→info，completed→success，failed→error，cancelled→text_disabled
   * @param status 任务状态（复用 ScheduleTaskStatus）
   * @return StyleManager 颜色 token 名
   */
  static getStatusColor(status: ScheduleTaskStatus): string {
    if (status === 'pending') return 'warning';
    if (status === 'running') return 'info';
    if (status === 'completed') return 'success';
    if (status === 'failed') return 'error';
    return 'text_disabled';
  }

  /**
   * 格式化任务执行时长
   * 规则：
   *   - undefined → "—"
   *   - <1000ms  → "n ms"（整数毫秒）
   *   - <60000ms → "n.nn s"（秒，保留 2 位小数）
   *   - >=60000ms → "M:SS"（分:秒，秒补零至 2 位）
   * @param durationMs 毫秒数，可选
   * @return 格式化后的字符串
   */
  static formatDuration(durationMs?: number): string {
    if (durationMs === undefined || durationMs === null) return '—';
    if (durationMs < 1000) return `${durationMs} ms`;
    if (durationMs < 60000) return `${(durationMs / 1000).toFixed(2)} s`;
    const totalSec = Math.floor(durationMs / 1000);
    const minutes = Math.floor(totalSec / 60);
    const seconds = totalSec % 60;
    return `${minutes}:${seconds.toString().padStart(2, '0')}`;
  }

  /**
   * 截断 result 文本，超长追加省略号
   * @param result 原始文本，可选
   * @param maxLen 最大保留长度，默认 100
   * @return 无值→"—"；超长→前 maxLen 字符 + "..."；未超→原样返回
   */
  static truncateResult(result?: string, maxLen: number = 100): string {
    if (result === undefined || result === null) return '—';
    if (result.length <= maxLen) return result;
    return result.substring(0, maxLen) + '...';
  }
}

@Component
export struct AgentComputerPage {
  private router = Router.getInstance();
  private sm = StyleManager.getInstance();

  build() {
    Column() {
      TopNavMenu({
        title: '计算机任务',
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
        Text('后端暂未提供计算机任务列表/登记接口；请在对话中通过 computer_* 工具执行计算机操作。')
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
