"""Assistant conversations of the signed-in account."""
from django.utils import timezone

from .models import Conversation

CURRENT_KEY = 'assistant_conversation'
MAX_CONVERSATIONS = 20
MAX_TURNS = 20


def owned(request, pk):
    pk = str(pk or '')
    if not (pk.isascii() and pk.isdecimal() and len(pk) < 19):
        return None
    return Conversation.objects.filter(user=request.user, pk=int(pk)).first()


def current(request):
    """The conversation a form was sent from, or the one last open in this session."""
    return owned(request, request.POST.get('conversation') or request.session.get(CURRENT_KEY))


def select(request, conversation):
    request.session[CURRENT_KEY] = conversation.pk if conversation else None


def add_turn(request, conversation, question, summary, agent):
    turns = conversation.turns if conversation else []
    # A browser refresh resubmits the last POST; the same turn again is that refresh.
    if not turns or turns[-1]['question'] != question or turns[-1]['summary'] != summary:
        now = timezone.now()
        turns = [*turns, {'question': question, 'summary': summary, 'agent': agent, 'timestamp': now.isoformat(),
                          'display_time': timezone.localtime(now).strftime('%Y-%m-%d %H:%M')}][-MAX_TURNS:]
        if conversation is None:
            conversation = Conversation(user=request.user, title=question[:80])
        conversation.turns = turns
        conversation.save()
        old = Conversation.objects.filter(user=request.user).values_list('pk', flat=True)[MAX_CONVERSATIONS:]
        Conversation.objects.filter(pk__in=list(old)).delete()
    select(request, conversation)
    return conversation


def manage(request):
    """Handle the buttons of the conversation list. True when the POST was one of them."""
    data = request.POST
    if data.get('clear_history') == '1':
        Conversation.objects.filter(user=request.user).delete()
        select(request, None)
    elif 'new_conversation' in data:
        select(request, None)
    elif 'open_conversation' in data:
        select(request, owned(request, data['open_conversation']))
    elif 'delete_conversation' in data:
        conversation = owned(request, data['delete_conversation'])
        if conversation:
            if request.session.get(CURRENT_KEY) == conversation.pk:
                select(request, None)
            conversation.delete()
    else:
        return False
    return True
