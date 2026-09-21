export interface SupplementWatch {
  active: boolean;
  originalSenderId: string;
  originalSenderName: string;
  expiresAt: string;
  remainingSeconds: number;
  messageCount: number;
  maxMessages: number;
}

export interface ConversationNotificationSettings {
  muteNotifications: boolean;
  pushUrgentOnly: boolean;
  bridgeBroadcast: boolean;
}

export interface Conversation {
  id: string;
  type: 'private' | 'group';
  title: string;
  targetId: string; // QQ Number or Group Number
  lastSenderName: string;
  lastMessageSnippet: string;
  lastMessageTime: string;
  unreadCount: number;
  activeTaskId?: string;
  supplementWatch?: SupplementWatch;
  notificationSettings: ConversationNotificationSettings;
}

export interface ConversationMessage {
  id: string;
  conversationId: string;
  senderId: string;
  senderName: string;
  isBot: boolean;
  isNotice: boolean; // passive typing or enter chat notification
  noticeText?: string;
  content: string;
  timestamp: string;
  associatedTaskId?: string;
}
