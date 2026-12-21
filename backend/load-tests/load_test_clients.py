"""Client commands for the isolated Docker databases used in load tests."""
import os
import subprocess


def require_credentials(*names):
    """Check the environment before creating fixtures, without printing secret values."""
    for name in names:
        if not os.environ.get(name):
            raise RuntimeError(f'Set {name} in the load-test environment')


def mysql_command(*args):
    # Docker copies the variable by name. Keep credentials out of argv and test logs.
    require_credentials('MYSQL_PWD')
    return ['docker', 'exec', '-i', '-e', 'MYSQL_PWD', 'mysql', 'mysql', '-uroot', *args]


def redis(*args, commands=None):
    # Only the Docker client gets the Redis CLI alias. Bulk commands use stdin.
    require_credentials('REDIS_PASSWORD')
    env = dict(os.environ, REDISCLI_AUTH=os.environ['REDIS_PASSWORD'])
    command = ['docker', 'exec', '-e', 'REDISCLI_AUTH']
    if commands is not None:
        command.append('-i')
    command.extend(['redis', 'redis-cli', '-n', '15', *args])
    result = subprocess.run(command, env=env, input=commands, text=True, check=True, capture_output=True)
    return result.stdout.strip()
