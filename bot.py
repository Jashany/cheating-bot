import os
import sys
import logging
import time
from typing import Optional
from dotenv import load_dotenv
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes
from telegram.constants import ChatAction, ParseMode
from openai import OpenAI

# Load environment variables
load_dotenv()

# Configure logging
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# Reduce httpx logging to WARNING to avoid spam
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("telegram").setLevel(logging.INFO)

# Validate required environment variables
REQUIRED_ENV_VARS = ['BOT_TOKEN', 'OPENAI_API_KEY']
missing_vars = [var for var in REQUIRED_ENV_VARS if not os.getenv(var)]

if missing_vars:
    logger.error(f"ERROR: Missing required environment variables: {', '.join(missing_vars)}")
    logger.error('Please create a .env file based on .env.example and fill in your API keys.')
    sys.exit(1)

# Initialize configuration
BOT_TOKEN = os.getenv('BOT_TOKEN')
OPENAI_API_KEY = os.getenv('OPENAI_API_KEY')
BOT_USERNAME = os.getenv('BOT_USERNAME', '').lower()
OPENAI_MODEL = os.getenv('OPENAI_MODEL', 'gpt-4o')

# Initialize OpenAI client with timeout configuration
openai_client = OpenAI(
    api_key=OPENAI_API_KEY,
    timeout=60.0  # 60 second timeout
)

logger.info(f'Starting Telegram Quiz Bot...')
logger.info(f'Using OpenAI model: {OPENAI_MODEL}')
logger.info(f'Bot username configured: "{BOT_USERNAME}" (empty means mention detection disabled)')


def is_bot_mentioned(message) -> bool:
    """
    Check if bot is mentioned in the message.

    Args:
        message: Telegram message object

    Returns:
        bool: True if bot is mentioned, False otherwise
    """
    if not message.entities:
        return False

    if not BOT_USERNAME:
        return False

    for entity in message.entities:
        # Check for @username mentions
        if entity.type == 'mention':
            mention_text = message.text[entity.offset:entity.offset + entity.length]
            mention = mention_text.lower().replace('@', '')

            if mention == BOT_USERNAME:
                return True

        # Check for text mentions (when user clicks on bot name)
        if entity.type == 'text_mention':
            if entity.user.is_bot and entity.user.username and entity.user.username.lower() == BOT_USERNAME:
                return True

    return False


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle photos sent to the bot."""
    start_time = time.time()
    user_info = f"{update.effective_user.first_name} ({update.effective_user.id})"
    chat_info = f"Chat: {update.effective_chat.title or 'Private'} ({update.effective_chat.id})"
    
    try:
        logger.info(f'📸 Photo received from {user_info} in {chat_info}')

        # Check if this is a group/supergroup chat
        chat_type = update.effective_chat.type
        is_group = chat_type in ['group', 'supergroup']
        logger.info(f'Chat type: {chat_type}, Is group: {is_group}')
        logger.info(f'Bot username for mention detection: "{BOT_USERNAME}"')

        # In groups, only respond if bot is mentioned
        if is_group:
            if not BOT_USERNAME:
                logger.warning('⚠️ BOT_USERNAME not set! Bot will not respond in groups. Please set BOT_USERNAME in .env file.')
                await update.message.reply_text(
                    "⚠️ Bot configuration error: BOT_USERNAME not set. Please contact the bot administrator."
                )
                return
                
            caption_text = update.message.caption or ''
            logger.info(f'Caption: "{caption_text}"')

            # Create a temporary message object for mention checking
            if update.message.caption_entities:
                # Check caption entities for mentions
                has_mention = False
                logger.info(f'Found {len(update.message.caption_entities)} caption entities')
                
                for entity in update.message.caption_entities:
                    logger.info(f'Entity type: {entity.type}, offset: {entity.offset}, length: {entity.length}')
                    
                    if entity.type == 'mention':
                        mention_text = caption_text[entity.offset:entity.offset + entity.length]
                        mention = mention_text.lower().replace('@', '')
                        logger.info(f'Found mention: {mention_text} -> {mention}')
                        
                        if BOT_USERNAME and mention == BOT_USERNAME:
                            has_mention = True
                            logger.info(f'✅ Bot mentioned! ({mention} == {BOT_USERNAME})')
                            break
                    elif entity.type == 'text_mention':
                        if entity.user.is_bot and entity.user.username and entity.user.username.lower() == BOT_USERNAME:
                            has_mention = True
                            logger.info(f'✅ Bot text mention found!')
                            break

                if not has_mention:
                    logger.info('❌ Ignoring photo - bot not mentioned in group')
                    return
            else:
                # No entities in caption, ignore
                logger.info('❌ Ignoring photo - no caption entities, bot not mentioned in group')
                return

        logger.info(f'🔄 Processing photo from {user_info}')

        # Show typing indicator
        logger.info('Sending typing indicator...')
        await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)

        # Get the highest resolution photo
        photo = update.message.photo[-1]
        logger.info(f'Photo info - File ID: {photo.file_id}, Size: {photo.width}x{photo.height}, File size: {photo.file_size} bytes')

        # Get file info from Telegram
        logger.info('Getting file URL from Telegram API...')
        file_start = time.time()
        file = await context.bot.get_file(photo.file_id)
        file_time = time.time() - file_start
        file_url = file.file_path
        logger.info(f'✅ File URL obtained in {file_time:.2f}s: {file_url}')

        # Get caption or use default prompt
        if update.message.caption:
            # Remove mentions from caption
            user_prompt = update.message.caption
            if update.message.caption_entities:
                # Remove @mentions
                import re
                user_prompt = re.sub(r'@\w+', '', user_prompt).strip()
            logger.info(f'Using custom prompt: "{user_prompt}"')
        else:
            user_prompt = 'Please analyze this quiz image and provide answers to all the questions shown. Format your response clearly with question numbers if applicable.'
            logger.info('Using default prompt')

        # Send to OpenAI Vision API
        logger.info(f'🤖 Sending to OpenAI API (model: {OPENAI_MODEL})...')
        openai_start = time.time()
        
        response = openai_client.chat.completions.create(
            model=OPENAI_MODEL,
            messages=[
                {
                    'role': 'user',
                    'content': [
                        {
                            'type': 'image_url',
                            'image_url': {
                                'url': file_url,
                            },
                        },
                        {
                            'type': 'text',
                            'text': user_prompt,
                        },
                    ],
                }
            ],
            max_completion_tokens=1500,
        )
        
        openai_time = time.time() - openai_start
        answer = response.choices[0].message.content
        
        logger.info(f'✅ OpenAI response received in {openai_time:.2f}s')
        logger.info(f'Response length: {len(answer)} characters')
        logger.info(f'Token usage - Prompt: {response.usage.prompt_tokens}, Completion: {response.usage.completion_tokens}, Total: {response.usage.total_tokens}')

        # Reply to the message
        logger.info('Sending reply...')
        reply_start = time.time()
        await update.message.reply_text(answer)
        reply_time = time.time() - reply_start
        
        total_time = time.time() - start_time
        logger.info(f'✅ Reply sent in {reply_time:.2f}s')
        logger.info(f'🎉 Successfully processed quiz image in {total_time:.2f}s total')

    except Exception as error:
        total_time = time.time() - start_time
        logger.error(f'❌ Error processing photo after {total_time:.2f}s: {error}')
        logger.error(f'Error type: {type(error).__name__}')
        
        # Log stack trace for debugging
        import traceback
        logger.error(f'Stack trace:\n{traceback.format_exc()}')

        error_message = 'Sorry, I encountered an error while analyzing the image.'

        # Provide more specific error messages
        error_str = str(error)
        if 'timeout' in error_str.lower() or 'timed out' in error_str.lower():
            error_message = 'Request timed out. The image might be too large or the API is slow. Please try again.'
            logger.error('🕐 Timeout error detected')
        elif 'insufficient_quota' in error_str or 'quota' in error_str.lower():
            error_message = 'OpenAI API quota exceeded. Please check your OpenAI account billing.'
            logger.error('💳 Quota error detected')
        elif '401' in error_str or 'authentication' in error_str.lower():
            error_message = 'OpenAI API authentication failed. Please check your API key.'
            logger.error('🔑 Authentication error detected')
        elif '400' in error_str:
            error_message = 'Invalid request to OpenAI API. The image might be too large or in an unsupported format.'
            logger.error('📷 Invalid request error detected')
        elif 'connection' in error_str.lower() or 'network' in error_str.lower():
            error_message = 'Network connection error. Please check your internet connection and try again.'
            logger.error('🌐 Network error detected')

        try:
            logger.info('Sending error message to user...')
            await update.message.reply_text(error_message)
        except Exception as reply_error:
            logger.error(f'❌ Failed to send error message: {reply_error}')


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle text mentions when bot is mentioned without a photo."""
    chat_type = update.effective_chat.type
    is_group = chat_type in ['group', 'supergroup']
    user_info = f"{update.effective_user.first_name} ({update.effective_user.id})"

    logger.info(f'💬 Text message from {user_info}, chat type: {chat_type}')

    # Only respond to mentions in groups
    if is_group and is_bot_mentioned(update.message):
        logger.info(f'🤖 Bot mentioned in group, sending help message')
        await update.message.reply_text(
            "Hi! Send me a photo with quiz questions and tag me, and I'll help you solve it using AI. "
            "You can also add a caption with specific instructions."
        )
    elif is_group:
        logger.info('📝 Text message in group but bot not mentioned, ignoring')
    else:
        logger.info('📝 Text message in private chat, ignoring')


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /start command."""
    user_info = f"{update.effective_user.first_name} ({update.effective_user.id})"
    logger.info(f'🚀 /start command from {user_info}')

    welcome_message = f"""
Welcome to Quiz Bot!

**How to use:**
1. In a group, send a photo containing quiz questions
2. Tag me (@{BOT_USERNAME or 'your_bot'}) in the caption or message
3. I'll analyze the image and provide answers using AI

**Optional:** Add custom instructions in the caption along with the tag.

**Example:**
Send a photo with caption: "@{BOT_USERNAME or 'your_bot'} solve this quiz"

Note: This bot uses OpenAI's vision model to analyze images.
"""

    await update.message.reply_text(welcome_message, parse_mode=ParseMode.MARKDOWN)


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /help command."""
    user_info = f"{update.effective_user.first_name} ({update.effective_user.id})"
    logger.info(f'❓ /help command from {user_info}')
    
    help_message = f"""
**Quiz Bot Help**

This bot analyzes quiz images and provides answers using AI.

**Commands:**
/start - Start the bot and see welcome message
/help - Show this help message
/ping - Check if bot is responsive

**Usage in Groups:**
1. Add this bot to your group
2. Send a photo with quiz questions
3. Mention the bot (@{BOT_USERNAME or 'your_bot'}) in the caption
4. The bot will analyze and respond with answers

**Tips:**
- Use high-quality, clear images for best results
- You can add specific instructions in the caption
- The bot only responds when mentioned in groups

**Privacy:**
- Bot only processes photos when mentioned
- No data is stored permanently
"""

    await update.message.reply_text(help_message, parse_mode=ParseMode.MARKDOWN)


async def ping_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /ping command."""
    user_info = f"{update.effective_user.first_name} ({update.effective_user.id})"
    logger.info(f'🏓 /ping command from {user_info}')
    await update.message.reply_text('Pong!')


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle errors."""
    logger.error(f'❌ Bot error: {context.error}')
    logger.error(f'Error type: {type(context.error).__name__}')
    
    # Log additional context if available
    if isinstance(update, Update):
        if update.effective_user:
            logger.error(f'User: {update.effective_user.first_name} ({update.effective_user.id})')
        if update.effective_chat:
            logger.error(f'Chat: {update.effective_chat.title or "Private"} ({update.effective_chat.id})')
        if update.effective_message:
            logger.error(f'Message type: {update.effective_message.content_type}')

    # Log stack trace for debugging
    import traceback
    logger.error(f'Stack trace:\n{traceback.format_exc()}')

    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text('An unexpected error occurred. Please try again later.')
        except Exception as e:
            logger.error(f'❌ Failed to send error message: {e}')


async def post_init(application: Application) -> None:
    """Post initialization - clear webhooks."""
    logger.info('🧹 Clearing any existing webhooks...')
    try:
        await application.bot.delete_webhook(drop_pending_updates=True)
        logger.info('✅ Webhook cleared successfully')
    except Exception as e:
        logger.error(f'❌ Failed to clear webhook: {e}')


def main() -> None:
    """Start the bot."""
    try:
        logger.info('🚀 Launching bot...')
        logger.info(f'🤖 Bot username: @{BOT_USERNAME}')
        logger.info(f'🔑 OpenAI model: {OPENAI_MODEL}')

        # Create the Application
        application = Application.builder().token(BOT_TOKEN).post_init(post_init).build()

        # Add handlers
        logger.info('📝 Registering handlers...')
        application.add_handler(CommandHandler('start', start_command))
        application.add_handler(CommandHandler('help', help_command))
        application.add_handler(CommandHandler('ping', ping_command))
        application.add_handler(MessageHandler(filters.PHOTO, handle_photo))
        application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

        # Add error handler
        application.add_error_handler(error_handler)

        logger.info('✅ Bot successfully configured!')
        logger.info(f'👤 Username: @{BOT_USERNAME}')
        logger.info('⏳ Starting polling... (Press Ctrl+C to stop)')

        # Start polling
        application.run_polling(
            allowed_updates=Update.ALL_TYPES, 
            drop_pending_updates=True,
            timeout=30,  # 30 second timeout for long polling
            read_timeout=20,  # 20 second read timeout
            write_timeout=20,  # 20 second write timeout
            connect_timeout=20  # 20 second connect timeout
        )

    except KeyboardInterrupt:
        logger.info('🛑 Bot stopped by user (Ctrl+C)')
    except Exception as err:
        logger.error(f'❌ Failed to start bot: {err}')
        logger.error(f'Error type: {type(err).__name__}')
        
        # Log stack trace
        import traceback
        logger.error(f'Stack trace:\n{traceback.format_exc()}')
        
        logger.error('\n🔧 Troubleshooting:')
        logger.error('1. Wait 60 seconds and try again')
        logger.error('2. Check if bot is running elsewhere')
        logger.error('3. Verify BOT_TOKEN is correct in .env file')
        logger.error('4. Check your internet connection')
        sys.exit(1)


if __name__ == '__main__':
    main()
