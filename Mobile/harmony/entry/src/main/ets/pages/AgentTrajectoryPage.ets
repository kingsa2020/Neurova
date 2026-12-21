/**
 * AgentTrajectoryPage - Agent 轨迹点页（H-19 能力边界）
 *
 * 后端轨迹数据在 /v1/trace/{id}/events 内，无独立轨迹点列表端点；
 * 页面保留入口并明示能力边界，不再调用不存在的 API 或展示必失败按钮。
 * TrajectoryViewHelper 保留供视图格式化与单测使用。
 */

import { TopNavMenu } from '../components/glass';
import { Router } from '../routing/Router';
import { StyleManager } from '../libs/style/StyleManager';

export class TrajectoryViewHelper {
  /**
   * 获取动作对应的图标 emoji
   * 映射：click→👆，type→⌨️，scroll→📜，screenshot→📷，think→💭，speak→💬，其他→❓
   * @param action 动作类型字符串
   * @return emoji 字符串
   */
  static getActionIcon(action: string): string {
    if (action === 'click') return '👆';
    if (action === 'type') return '⌨️';
    if (action === 'scroll') return '📜';
    if (action === 'screenshot') return '📷';
    if (action === 'think') return '💭';
    if (action === 'speak') return '💬';
    return '❓';
  }

  /**
   * 获取动作对应的中文标签
   * 映射：click→点击，type→输入，scroll→滚动，screenshot→截图，think→思考，speak→说话，其他→未知
   * @param action 动作类型字符串
   * @return 中文短名
   */
  static getActionLabel(action: string): string {
    if (action === 'click') return '点击';
    if (action === 'type') return '输入';
    if (action === 'scroll') return '滚动';
    if (action === 'screenshot') return '截图';
    if (action === 'think') return '思考';
    if (action === 'speak') return '说话';
    return '未知';
  }

  /**
   * 格式化步骤序号
   * @param step 步骤序号
   * @return "步骤 n" 格式字符串
   */
  static formatStep(step: number): string {
    return `步骤 ${step}`;
  }

  /**
   * 格式化奖励值
   * @param reward 奖励值；undefined 表示无奖励
   * @return 无值→"—"，正数→"+n.nn"（带正号），负数→"n.nn"（保留负号），0→"0.00"
   */
  static formatReward(reward: number | undefined): string {
    if (reward === undefined) return '—';
    if (reward > 0) return `+${reward.toFixed(2)}`;
    if (reward < 0) return reward.toFixed(2);
    return '0.00';
  }

  /**
   * 截断观察内容，超长时截取 maxLen 字符并追加省略号
   * @param observation 原始观察内容
   * @param maxLen 最大字符数；默认 150
   * @return 截断后的内容；未超长则原样返回
   */
  static truncateObservation(observation: string, maxLen: number = 150): string {
    if (observation.length <= maxLen) return observation;
    return observation.substring(0, maxLen) + '...';
  }

  /**
   * 格式化时间戳为 YYYY-MM-DD HH:mm:ss
   * @param ts ISO 字符串或时间戳字符串
   * @return 格式化后的时间；无效值回退 "未知"
   */
  static formatTimestamp(ts: string): string {
    if (!ts) return '未知';
    const d = new Date(ts);
    if (isNaN(d.getTime())) return '未知';
    const yyyy = d.getFullYear();
    const MM = (d.getMonth() + 1).toString().padStart(2, '0');
    const dd = d.getDate().toString().padStart(2, '0');
    const hh = d.getHours().toString().padStart(2, '0');
    const mm = d.getMinutes().toString().padStart(2, '0');
    const ss = d.getSeconds().toString().padStart(2, '0');
    return `${yyyy}-${MM}-${dd} ${hh}:${mm}:${ss}`;
  }
}

@Component
export struct AgentTrajectoryPage {
  private router = Router.getInstance();
  private sm = StyleManager.getInstance();

  build() {
    Column() {
      TopNavMenu({
        title: '轨迹点',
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
        Text('后端暂未提供独立轨迹点列表接口；执行轨迹请在追踪条目或完整轨迹详情中查看。')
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
