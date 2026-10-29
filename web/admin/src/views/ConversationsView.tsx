import React, { useState, useEffect, useCallback, useRef } from 'react';
import { useApp } from '../context/AppContext';
import { Conversation, ConversationMessage } from '../types/conversation';
import {
  Users,
  User,
  Clock,
  Send,
  StopCircle,
  ExternalLink,
  Loader2,
  Info,
  RefreshCw,
} from 'lucide-react';
import { Badge } from '../components/Badge';
import { Button } from '../components/Button';
import { EmptyState } from '../components/EmptyState';
import { useVisiblePolling } from '../hooks/useVisiblePolling';

const replyLabels: Record<string, string> = { progress: '进展回复', needs_input: '请求补充', final: '结果回复', done: '结果回复', error: '异常说明' };
const goalLabels: Record<string, string> = { queued: '待执行', running: '工作仍在进行', recovering: '恢复中', waiting: '等待补充', blocked: '工作受阻', failed: '执行失败', completed: '工作已完成', cancelled: '已取消' };

const MessageEvidence: React.FC<{ message: ConversationMessage }> = ({ message: m }) => (
  <div className="flex flex-wrap items-center gap-1.5 mt-2" aria-label="消息处理记录">
    {m.isBot ? <>
      {m.replyKind && <Badge>{replyLabels[m.replyKind] || '回复'}</Badge>}
      {m.deliveryStatus && <Badge variant={m.deliveryStatus === 'delivered' ? 'success' : m.deliveryStatus === 'failed' ? 'danger' : 'warning'}>
        {m.deliveryStatus === 'delivered' ? 'QQ 已确认送达' : m.deliveryStatus === 'failed' ? '发送失败' : '送达待核对'}
      </Badge>}
    </> : <>
      {m.ingressState && <Badge>已保存</Badge>}
      {m.executorAcceptedAt ? <span title={`插入确认：${new Date(m.executorAcceptedAt).toLocaleString('zh-CN')}`}><Badge variant="info">已确认插入</Badge></span>
        : m.readAt ? <span title="仅读取了收件箱，不代表插入已确认或工作已完成。"><Badge>已读取</Badge></span> : null}
    </>}
    {m.goalStatus && <Badge variant={m.goalStatus === 'blocked' || m.goalStatus === 'failed' ? 'warning' : 'neutral'}>{goalLabels[m.goalStatus] || '状态待核对'}</Badge>}
  </div>
);

export const ConversationsView: React.FC = () => {
  const { transport, openTaskDetail, addToast, mode, bootstrap } = useApp();

  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [activeConvId, setActiveConvId] = useState<string | null>(null);
  const activeConvIdRef = useRef<string | null>(null);
  activeConvIdRef.current = activeConvId;

  const [activeConversation, setActiveConversation] = useState<Conversation | null>(null);
  const [messages, setMessages] = useState<ConversationMessage[]>([]);
  const [loading, setLoading] = useState(true);
  const [msgLoading, setMsgLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [listRefreshError, setListRefreshError] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const listRequestRef = useRef(0);
  const refreshBusyRef = useRef(false);

  // Draft message state isolated per conversation (Review 2 Item 10)
  const [draftsByConv, setDraftsByConv] = useState<Record<string, string>>({});
  const [sendingDraft, setSendingDraft] = useState(false);
  const [stoppingWatch, setStoppingWatch] = useState(false);
  const [stopWatchOpStatus, setStopWatchOpStatus] = useState<string | null>(null);
  const [typeFilter, setTypeFilter] = useState<'all' | 'group' | 'private'>('all');

  // Dynamic ticking timer for truthful countdown calculation (Review 2 Item 10)
  const [now, setNow] = useState<number>(Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);

  const detailReqSeqRef = useRef<number>(0);
  const canMutate = bootstrap?.capabilities.canMutateTasks ?? false;

  const currentDraft = activeConvId ? draftsByConv[activeConvId] || '' : '';
  const selectConversation = useCallback((id: string | null) => {
    if (activeConvIdRef.current === id) return;
    activeConvIdRef.current = id;
    detailReqSeqRef.current++;
    setActiveConvId(id);
    setActiveConversation(null);
    setMessages([]);
    setDetailError(null);
    setMsgLoading(!!id);
    setStopWatchOpStatus(null);
    setStoppingWatch(false);
  }, []);
  const setDraft = (val: string) => {
    if (activeConvId) {
      setDraftsByConv((prev) => ({ ...prev, [activeConvId]: val }));
    }
  };

  const loadConversations = useCallback(async (background = false) => {
    const request = ++listRequestRef.current;
    if (!background) { setLoading(true); setError(null); }
    try {
      const list = await transport.getConversations();
      if (request !== listRequestRef.current) return;
      setConversations(list);
      setError(null);
      setListRefreshError(false);
      if (!list.some(item => item.id === activeConvIdRef.current)) selectConversation(list[0]?.id || null);
    } catch (err: any) {
      if (request !== listRequestRef.current) return;
      if (background) setListRefreshError(true);
      else setError(err.message || '加载会话列表失败');
    } finally {
      if (request === listRequestRef.current) setLoading(false);
    }
  }, [transport, selectConversation]);

  useEffect(() => {
    loadConversations();
  }, [loadConversations]);

  const loadConversationDetail = useCallback(
    async (id: string, background = false) => {
      const seq = ++detailReqSeqRef.current;
      if (!background) { setMsgLoading(true); setDetailError(null); }
      try {
        const { conversation, messages } = await transport.getConversation(id);
        if (detailReqSeqRef.current !== seq || activeConvIdRef.current !== id) return;
        if (conversation.id !== id) throw new Error('返回的会话不匹配，请重新读取');
        setActiveConversation(conversation);
        setMessages(messages);
        setDetailError(null);
      } catch (err: any) {
        if (detailReqSeqRef.current !== seq || activeConvIdRef.current !== id) return;
        setDetailError(err.message || '获取会话详情失败');
      } finally {
        if (detailReqSeqRef.current === seq) {
          setMsgLoading(false);
        }
      }
    },
    [transport]
  );

  useEffect(() => {
    if (activeConvId) {
      loadConversationDetail(activeConvId);
    }
  }, [activeConvId, loadConversationDetail]);

  const refreshConversations = async () => {
    if (refreshBusyRef.current) return;
    refreshBusyRef.current = true;
    setRefreshing(true);
    const id = activeConvIdRef.current;
    try { await Promise.all([loadConversations(true), id ? loadConversationDetail(id, true) : Promise.resolve()]); }
    finally { refreshBusyRef.current = false; setRefreshing(false); }
  };
  useVisiblePolling(refreshConversations, mode === 'live' && !loading);
  useEffect(() => () => {
    listRequestRef.current++;
    detailReqSeqRef.current++;
    activeConvIdRef.current = null;
  }, []);

  const handleStopWatch = async () => {
    if (!activeConversation || !canMutate || stoppingWatch || mode === 'live') return;
    setStoppingWatch(true);
    try {
      const op = await transport.stopConversationWatch(activeConversation.id);
      setStopWatchOpStatus(op.status);
      if (op.status === 'confirmed') {
        addToast({
          type: 'success',
          message: op.message || '已终止会话追问观察窗口',
        });
        await loadConversationDetail(activeConversation.id);
        await loadConversations();
        setStoppingWatch(false);
      } else {
        addToast({
          type: 'warn',
          message: `操作已受理但回执未确认 [${op.status}]：${op.message || '等待后端回执核对中'}`,
        });
        // Keep stoppingWatch active/locked on non-confirmed receipt to prevent repeat mutation
      }
    } catch (err: any) {
      addToast({
        type: 'error',
        message: err.message || '停止追问观察失败',
      });
      setStoppingWatch(false);
    }
  };

  const handleExplicitSend = () => {
    if (!currentDraft.trim() || !activeConversation || activeConversation.id !== activeConvIdRef.current || sendingDraft) return;

    if (mode === 'live') {
      addToast({
        type: 'warn',
        message: '生产模式未开放 Web 控制台直接向 QQ 发送消息通道，此操作仅在 Demo 模式可用',
      });
      return;
    }

    const targetConvId = activeConversation.id;
    const textToSend = currentDraft.trim();
    setSendingDraft(true);

    setTimeout(() => {
      // Clear draft for this target conversation
      setDraftsByConv((prev) => ({ ...prev, [targetConvId]: '' }));

      const newMsg: ConversationMessage = {
        id: `cmsg-${Date.now()}`,
        conversationId: targetConvId,
        senderId: 'admin-web',
        senderName: '管理员 (Web 控制台)',
        isBot: false,
        isNotice: false,
        content: textToSend,
        timestamp: new Date().toISOString(),
        associatedTaskId: activeConversation.activeTaskId,
      };

      // Only append if the user is still viewing the same conversation
      if (activeConvIdRef.current === targetConvId) {
        setMessages((prev) => [...prev, newMsg]);
      }
      setSendingDraft(false);

      addToast({
        type: 'success',
        message: '消息已通过控制台下发至会话路由（仿真）',
      });
    }, 400);
  };

  const filteredConversations = conversations.filter((c) => {
    if (typeFilter === 'group') return c.type === 'group';
    if (typeFilter === 'private') return c.type === 'private';
    return true;
  });

  // Truthful countdown calculation from expiresAt (capped at zero)
  let watchRemainingSeconds = 0;
  let isWatchActive = false;
  if (activeConversation?.supplementWatch?.active) {
    if (activeConversation.supplementWatch.expiresAt) {
      const diffMs = new Date(activeConversation.supplementWatch.expiresAt).getTime() - now;
      watchRemainingSeconds = Math.max(0, Math.floor(diffMs / 1000));
    } else {
      watchRemainingSeconds = Math.max(0, activeConversation.supplementWatch.remainingSeconds || 0);
    }
    isWatchActive = watchRemainingSeconds > 0;
  }

  return (
    <div className="space-y-4 pb-12" data-testid="conversations-container">
      {/* Header */}
      <div className="border-b border-console-800 pb-4 flex flex-wrap items-center justify-between gap-3">
        <div>
        <h2 className="text-xl font-semibold text-console-100 tracking-tight">会话</h2>
        <p className="text-xs text-console-400 mt-0.5">
          审查群聊与私聊会话隔离、追问观察窗口、被动通知状态及任务路由关系
        </p>
        </div>
        <Button size="sm" loading={refreshing} disabled={loading || msgLoading} onClick={refreshConversations}><RefreshCw className="w-3.5 h-3.5" />刷新会话</Button>
      </div>
      {listRefreshError && <p role="status" className="text-xs text-amber-400">会话列表刷新失败，当前显示上次读取结果；连接恢复后会继续更新。</p>}

      {loading ? (
        <div className="p-12 text-center">
          <Loader2 className="w-6 h-6 animate-spin text-accent mx-auto mb-2" />
          <p className="text-xs text-console-400">正在同步会话通道...</p>
        </div>
      ) : error ? (
        <EmptyState
          isError
          title="加载会话失败"
          description={error}
          actionLabel="重试"
          onAction={() => loadConversations()}
        />
      ) : (
        /* Responsive Grid: natural height on mobile, full height on desktop (Review 3 Item 3) */
        <div className="grid grid-cols-1 md:grid-cols-12 gap-4 md:h-[calc(100vh-14rem)] md:min-h-[580px]">
          {/* Conversation List (4 Cols) */}
          <div className="md:col-span-4 lg:col-span-4 flex flex-col rounded-lg border border-console-800 bg-console-900 overflow-hidden max-h-56 md:max-h-none md:h-full shrink-0">
            <div className="p-3 border-b border-console-800 flex items-center justify-between gap-2">
              <div className="flex rounded bg-console-950 p-0.5 text-[11px] font-medium border border-console-800">
                <button
                  onClick={() => setTypeFilter('all')}
                  className={`px-2 py-1 rounded transition-colors ${
                    typeFilter === 'all'
                      ? 'bg-console-800 text-console-100'
                      : 'text-console-400 hover:text-console-200'
                  }`}
                >
                  全部
                </button>
                <button
                  onClick={() => setTypeFilter('group')}
                  className={`px-2 py-1 rounded transition-colors ${
                    typeFilter === 'group'
                      ? 'bg-console-800 text-console-100'
                      : 'text-console-400 hover:text-console-200'
                  }`}
                >
                  群聊
                </button>
                <button
                  onClick={() => setTypeFilter('private')}
                  className={`px-2 py-1 rounded transition-colors ${
                    typeFilter === 'private'
                      ? 'bg-console-800 text-console-100'
                      : 'text-console-400 hover:text-console-200'
                  }`}
                >
                  私聊
                </button>
              </div>

              <span className="text-[11px] text-console-500 font-mono">
                {filteredConversations.length} 通道
              </span>
            </div>

            <div className="flex-1 overflow-y-auto divide-y divide-console-850">
              {filteredConversations.map((conv) => {
                const isSelected = activeConvId === conv.id;
                return (
                  <button
                    type="button"
                    key={conv.id}
                    aria-pressed={isSelected}
                    onClick={() => selectConversation(conv.id)}
                    className={`w-full text-left p-3 cursor-pointer transition-colors space-y-1 focus-visible:outline focus-visible:outline-accent ${
                      isSelected
                        ? 'bg-console-850 border-l-2 border-accent text-content-strong'
                        : 'hover:bg-console-850/50 text-console-300'
                    }`}
                  >
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-1.5 font-medium text-xs truncate max-w-[170px]">
                        {conv.type === 'group' ? (
                          <Users className="w-3.5 h-3.5 text-sky-400 shrink-0" />
                        ) : (
                          <User className="w-3.5 h-3.5 text-emerald-400 shrink-0" />
                        )}
                        <span className="truncate">{conv.title}</span>
                      </div>
                      <span className="text-[10px] text-console-500 font-mono">
                        {new Date(conv.lastMessageTime).toLocaleTimeString('zh-CN', {
                          hour: '2-digit',
                          minute: '2-digit',
                        })}
                      </span>
                    </div>

                    <div className="text-[11px] text-console-400 truncate">
                      {conv.lastMessageSnippet}
                    </div>

                    <div className="flex items-center justify-between text-[10px]">
                      <span className="text-console-500 font-mono">ID: {conv.targetId}</span>
                      {conv.supplementWatch?.active && (!conv.supplementWatch.expiresAt || new Date(conv.supplementWatch.expiresAt).getTime() > now) && (
                        <span className="text-amber-400 flex items-center gap-1 font-mono">
                          <span className="w-1.5 h-1.5 rounded-full bg-amber-400 animate-pulse" />
                          观察中 ({conv.supplementWatch.messageCount}/{conv.supplementWatch.maxMessages})
                        </span>
                      )}
                    </div>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Bound the timeline on phones too; messages scroll inside this panel. */}
          <div className="md:col-span-8 lg:col-span-8 flex flex-col rounded-lg border border-console-800 bg-console-900 overflow-hidden h-[75dvh] min-h-[480px] md:min-h-0 md:h-full">
            {activeConversation?.id === activeConvId && activeConversation ? (
              <>
                {/* Conversation Header & Supplement Watch Bar */}
                <div className="p-3.5 border-b border-console-800 bg-console-950 flex flex-col gap-2 shrink-0">
                  <div className="flex items-center justify-between flex-wrap gap-2">
                    <div className="flex items-center gap-2">
                      <h3 className="text-sm font-semibold text-console-100">
                        {activeConversation.title}
                      </h3>
                      <Badge variant={activeConversation.type === 'group' ? 'info' : 'success'}>
                        {activeConversation.type === 'group' ? 'QQ 群聊' : 'QQ 私聊'}
                      </Badge>
                      <span className="text-xs text-console-400 font-mono">
                        目标: {activeConversation.targetId}
                      </span>
                    </div>

                    {activeConversation.activeTaskId && (
                      <button
                        onClick={() => openTaskDetail(activeConversation.activeTaskId!)}
                        className="text-xs text-accent hover:underline flex items-center gap-1 font-mono"
                      >
                        关联任务: {activeConversation.activeTaskId}
                        <ExternalLink className="w-3 h-3" />
                      </button>
                    )}
                  </div>

                  {/* Supplement Watch Widget (Truthful countdown capped at zero) */}
                  {isWatchActive && activeConversation.supplementWatch ? (
                    <div className="flex items-center justify-between p-2 rounded bg-amber-950/40 border border-amber-800/60 text-xs text-amber-200 flex-wrap gap-2">
                      <div className="flex items-center gap-2">
                        <Clock className="w-4 h-4 text-amber-400 shrink-0" />
                        <div>
                          <span className="font-semibold">追问观察窗口生效中：</span>
                          <span className="text-amber-300">
                            原始发起人: {activeConversation.supplementWatch.originalSenderName} · 倒计时{' '}
                            {Math.floor(watchRemainingSeconds / 60)}分
                            {watchRemainingSeconds % 60}秒 · 追问消息数{' '}
                            {activeConversation.supplementWatch.messageCount}/
                            {activeConversation.supplementWatch.maxMessages}
                          </span>
                        </div>
                      </div>

                      <Button
                        size="sm"
                        variant="danger"
                        loading={stoppingWatch}
                        disabled={
                          !canMutate ||
                          stoppingWatch ||
                          mode === 'live' ||
                          stopWatchOpStatus === 'pending' ||
                          stopWatchOpStatus === 'unknown'
                        }
                        disabledReason={
                          !canMutate
                            ? '无操作权限'
                            : mode === 'live'
                            ? '生产环境尚未接入回执核对，当前禁用此操作'
                            : stopWatchOpStatus
                            ? `回执未决 [${stopWatchOpStatus}]，禁止重复提交`
                            : undefined
                        }
                        onClick={handleStopWatch}
                        className="py-1 px-2 text-xs"
                      >
                        <StopCircle className="w-3 h-3 mr-1" />
                        提前结束观察
                      </Button>
                    </div>
                  ) : (
                    <div className="text-[11px] text-console-500 flex items-center gap-1.5">
                      <Info className="w-3.5 h-3.5 text-console-400" />
                      当前没有有效的追问观察窗口
                    </div>
                  )}
                </div>

                {detailError && <div role="status" className="p-3 text-xs text-amber-400 border-b border-console-800 space-y-2">
                  <p>会话详情刷新失败，当前显示上次读取结果：{detailError}</p>
                  <Button size="sm" disabled={msgLoading || refreshing} onClick={() => loadConversationDetail(activeConversation.id, true)}>重试会话详情</Button>
                </div>}

                {/* Messages Body (Usable height on mobile) */}
                <div data-testid="conversation-timeline" className="flex-1 flex flex-col p-4 overflow-y-auto gap-3 bg-console-950/40 min-h-0">
                  <p className="text-[11px] text-console-500 text-center shrink-0">
                    {activeConversation.historyTruncated ? '仅展示最近 100 条记录。' : '展示已保存的消息和机器人回复。'}
                    插入确认、工作结果和 QQ 送达分别记录。
                  </p>
                  {msgLoading ? (
                    <div className="p-8 text-center text-xs text-console-400">
                      <Loader2 className="w-5 h-5 animate-spin mx-auto mb-1 text-accent" />
                      加载会话历史中...
                    </div>
                  ) : messages.length === 0 ? (
                    <div className="p-8 text-center text-xs text-console-500">
                      该会话暂无可见消息流水
                    </div>
                  ) : (
                    messages.map((m) => {
                      if (m.isNotice) {
                        return (
                          <div
                            key={m.id}
                            className="flex items-center justify-center my-2 text-[11px] text-console-500 italic"
                          >
                            <span className="px-2.5 py-0.5 rounded-full bg-console-850 border border-console-800">
                              {m.noticeText}
                            </span>
                          </div>
                        );
                      }

                      return (
                        <div
                          key={m.id}
                          data-testid={`conversation-message-${m.id}`}
                          className={`flex flex-col shrink-0 max-w-[95%] sm:max-w-[85%] min-w-0 rounded-lg p-3 text-xs leading-relaxed ${
                            m.isBot
                              ? 'bg-console-850 border border-console-750 self-start text-console-200'
                              : 'bg-accent/15 border border-accent/30 self-end text-console-100'
                          }`}
                        >
                          <div className="flex items-center justify-between gap-3 text-[10px] text-console-400 mb-1">
                            <span className="font-semibold text-console-300">
                              {m.senderName}
                            </span>
                            <span className="font-mono">
                              {new Date(m.timestamp).toLocaleTimeString('zh-CN')}
                            </span>
                          </div>

                          {m.isBot && m.replyToMessageId && <div className="text-[10px] text-console-400 border-l-2 border-console-700 pl-2 mb-2 break-words">
                            回复 {m.replyToSenderName || '原消息发送人'} · 原消息 {m.replyToMessageId}
                          </div>}
                          <div className={`whitespace-pre-wrap break-words [overflow-wrap:anywhere] ${m.bodyUnavailable ? 'italic text-console-400' : ''}`}>{m.content}</div>
                          <MessageEvidence message={m} />

                          {m.associatedTaskId && (
                            <div className="mt-1.5 pt-1 border-t border-console-800 flex items-center justify-between text-[10px]">
                              <span className="text-console-500 truncate mr-2" title={m.goalTitle || m.associatedTaskId}>
                                {m.goalTitle || '关联工作'}
                              </span>
                              <button
                                onClick={() => openTaskDetail(m.associatedTaskId!)}
                                className="text-accent hover:underline flex items-center gap-0.5 shrink-0"
                              >
                                查看 <ExternalLink className="w-2.5 h-2.5" />
                              </button>
                            </div>
                          )}
                        </div>
                      );
                    })
                  )}
                </div>

                {/* Explicit Target Draft Send (Disabled in Live, isolated drafts per conv) */}
                <div className="p-3 border-t border-console-800 bg-console-900 shrink-0 space-y-2">
                  <div className="flex items-center justify-between text-[11px] text-console-500">
                    <span>
                      下发目标: <span className="text-console-300 font-medium">{activeConversation.title}</span> ({activeConversation.targetId})
                    </span>
                    <span className="text-amber-400">
                      {mode === 'live'
                        ? '生产模式未开放直接发信通道'
                        : '需显式点击“发送”，禁止自动静默派发'}
                    </span>
                  </div>

                  <div className="flex items-center gap-2">
                    <label htmlFor="conversation-draft-input" className="sr-only">输入下发消息</label>
                    <input
                      id="conversation-draft-input"
                      type="text"
                      value={currentDraft}
                      onChange={(e) => setDraft(e.target.value)}
                      placeholder={
                        mode === 'live'
                          ? '生产模式控制台仅作只读审计，不支持直接向 QQ 派发消息...'
                          : '输入以管理员身份下发至该群/私聊的指令消息...'
                      }
                      disabled={mode === 'live'}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') handleExplicitSend();
                      }}
                      className="flex-1 bg-console-950 border border-console-700 rounded px-3 py-2 text-xs text-console-100 placeholder:text-console-500 focus:border-accent focus:outline-none disabled:opacity-60 disabled:cursor-not-allowed"
                    />
                    <Button
                      size="sm"
                      variant="primary"
                      loading={sendingDraft}
                      disabled={mode === 'live' || !canMutate || !currentDraft.trim() || sendingDraft}
                      disabledReason={
                        mode === 'live'
                          ? '生产模式未开放 Web 控制台直接投递 QQ 消息通道 (只读)'
                          : !canMutate
                          ? '无操作权限'
                          : undefined
                      }
                      onClick={handleExplicitSend}
                    >
                      <Send className="w-3.5 h-3.5 mr-1" />
                      发送消息
                    </Button>
                  </div>
                </div>
              </>
            ) : msgLoading ? (
              <div className="p-12 text-center text-xs text-console-400"><Loader2 className="w-5 h-5 animate-spin mx-auto mb-2 text-accent" />加载会话历史中...</div>
            ) : detailError ? (
              <EmptyState isError title="无法加载会话详情" description={detailError} actionLabel="重试会话详情" onAction={() => { if (activeConvId) void loadConversationDetail(activeConvId); }} />
            ) : (
              <div className="p-12 text-center text-xs text-console-400">
                请选择左侧会话
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
};
