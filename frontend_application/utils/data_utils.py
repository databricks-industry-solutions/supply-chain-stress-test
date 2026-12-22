from typing import Dict, List, Optional
from datetime import datetime
from functools import lru_cache
import copy
import logging
from .chat_database import ChatDatabase
from .chat_history_cache import ChatHistoryCache
from fastapi import Header, HTTPException
from databricks.sdk import WorkspaceClient
from .models import MessageResponse

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _local_user() -> dict:
    """Identity of the configured Databricks CLI profile, for local development."""
    me = WorkspaceClient().current_user.me()
    return {"email": me.user_name, "user_id": me.id, "username": me.user_name,
            "displayName": me.display_name}


async def get_user_info(
    x_forwarded_email: Optional[str] = Header(None),
    x_forwarded_user: Optional[str] = Header(None),
    x_forwarded_preferred_username: Optional[str] = Header(None),
) -> dict:
    """Identify the caller.

    Databricks Apps authenticates every request and forwards the user's identity in
    X-Forwarded-* headers. Locally (no proxy in front of the app) fall back to the
    identity of the Databricks CLI profile.
    """
    if x_forwarded_email or x_forwarded_user:
        email = x_forwarded_email or x_forwarded_preferred_username or x_forwarded_user
        return {"email": email, "user_id": x_forwarded_user or email, "username": email,
                "displayName": x_forwarded_preferred_username or email}
    try:
        return _local_user()
    except Exception as e:
        logger.error(f"Error getting user info: {str(e)}")
        raise HTTPException(status_code=401, detail="Authentication failed")

async def load_chat_history(session_id: str, user_id: str, is_first_message: bool, chat_history_cache: ChatHistoryCache, chat_db: ChatDatabase) -> List[Dict]:
    """
    Load chat history with caching mechanism.
    Returns chat history in cache format.
    """
    # Try to get from cache first
    chat_history = copy.deepcopy(chat_history_cache.get_history(session_id))
    if chat_history:
        chat_history = convert_messages_to_cache_format(chat_history.messages)
    # If cache is empty and not first message, load from database
    elif not chat_history and not is_first_message:
        chat_data = chat_db.get_chat(session_id, user_id)
        if chat_data and chat_data.messages:
            # Convert to cache format
            chat_history = convert_messages_to_cache_format(chat_data.messages)
            # Store in cache
            for msg in chat_history:
                message_response = MessageResponse(
                    message_id=msg["message_id"],
                    content=msg["content"],
                    role=msg["role"],
                    timestamp=msg["timestamp"],
                    created_at=msg["created_at"]
                )
                chat_history_cache.add_message(session_id, message_response)
    
    return chat_history or []

def convert_messages_to_cache_format(messages: List) -> List[Dict]:
    """
    Convert database messages to cache format.
    Returns last 20 messages in cache format.
    """
    if not messages:
        return []
    formatted_messages = []
    for msg in messages[-20:]:
        formatted_messages.append({
            "role": msg.role,
            "content": msg.content,
            "message_id": msg.message_id,
            "timestamp": msg.timestamp.isoformat() if isinstance(msg.timestamp, datetime) else msg.timestamp,   
            "created_at": msg.created_at.isoformat() if isinstance(msg.created_at, datetime) else msg.created_at
        })
    return formatted_messages
    
def create_response_data(
    message_id: str,
    content: str,
    sources: Optional[List],
    ttft: Optional[float],
    total_time: float,
    timestamp: Optional[str] = None,
    trace_id: Optional[str] = None,
    tool_calls: Optional[List] = None,
    tool_responses: Optional[List] = None
) -> Dict:
    """Create standardized response data for both streaming and non-streaming responses."""
    # Convert content to string if it's a dictionary
    if isinstance(content, dict):
        content = content.get('content', '')
    if isinstance(timestamp, datetime):
        timestamp = timestamp.isoformat()
    # Create response data
    response_data = {
        'message_id': message_id,
        'content': content,
        'sources': sources if sources else None,
        'metrics': {
            'timeToFirstToken': ttft,
            'totalTime': total_time
        }
    }
    
    # Add trace_id if provided
    if trace_id:
        response_data['trace_id'] = trace_id
    
    # Add tool_calls if provided
    if tool_calls:
        response_data['tool_calls'] = tool_calls
    
    # Add tool_responses if provided
    if tool_responses:
        response_data['tool_responses'] = tool_responses
    
    # Add timestamp if provided
    if timestamp:
        response_data['timestamp'] = timestamp
        
    # Convert any datetime objects in the response to strings
    return response_data
