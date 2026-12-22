import { onBeforeUnmount, ref } from 'vue'

/**
 * dock 预览面板 object URL 所有权（台账 #11/#12，§4.7 F-32 收口四处重复 releaseSrc）：
 * - 面板自建（artifactId/fileId fetch 转 object URL）或 data.createdBy === 'panel'
 *   的 URL 归面板释放；
 * - 外来 URL（服务端直链/消息自有 blob）一律不 revoke——消息 blob 由
 *   store.revokeMessageBlobUrls 统一释放。
 */
export function useOwnedPreviewSrc() {
  const src = ref('')
  let ownedUrl = ''
  function release(): void {
    if (ownedUrl) {
      URL.revokeObjectURL(ownedUrl)
      ownedUrl = ''
    }
    src.value = ''
  }
  function setOwned(url: string): void {
    release()
    ownedUrl = url
    src.value = url
  }
  function setBorrowed(url: string): void {
    release()
    src.value = url
  }
  onBeforeUnmount(release)
  return { src, release, setOwned, setBorrowed }
}
