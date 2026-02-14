from functools import wraps
from django.shortcuts import redirect, render

def role_required(*roles):
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped_view(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect('login')
            user_role = getattr(getattr(request.user, 'profile', None), 'role', None)
            if user_role in roles:
                return view_func(request, *args, **kwargs)
            return render(request, '403.html', status=403)
        return _wrapped_view
    return decorator
