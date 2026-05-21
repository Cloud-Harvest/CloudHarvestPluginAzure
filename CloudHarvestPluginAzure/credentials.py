# Packages required to retrieve and store Azure credentials
from azure.core.credentials import AccessToken
from azure.identity import DefaultAzureCredential
from azure.mgmt.subscription import SubscriptionClient
from azure.mgmt.subscription.models import Subscription
from azure.mgmt.resource import ResourceManagementClient
from msal import SerializableTokenCache, PublicClientApplication

from logging import getLogger
logger = getLogger('harvest')


class CachedSubscriptions:
    # We effectively create three indexes of information for quick lookup: subscriptions, resource groups,
    # and resource groups by location.
    subscriptions = {}
    resource_groups = {}
    resource_groups_by_location = {}

    refresh_thread = None

    @staticmethod
    def refresh_all_subscriptions():
        """
        Generates an index of subscriptions, resource groups, and locations.
        :return: None
        """
    
        by_subscription_results = {}
        by_resource_group_results = {}
        by_resource_group_location_results = {}

        credential = get_credential()

        # Generate a list of subscriptions using the local credentials
        # IDE note: DefaultAzureCredential() is sometimes highlighted as being an incompatible credential for the
        # SubscriptionClient() credential argument. However, DefaultAzureCredential is of the TokenCredential type
        # and is a valid input for SubscriptionClient (or anywhere else TokenCredential is expected).
        subscriptions = [sub for sub in SubscriptionClient(credential).subscriptions.list()]

        # Iterate over the subscriptions to collect their configurations and resource group information.
        for subscription in subscriptions:
            resource_groups = [
                group.as_dict() for group in
                ResourceManagementClient(credential=credential, subscription_id=subscription.subscription_id).resource_groups.list()
            ]

            # Record the results for this subscription by subscription id.
            by_subscription_results.update(
                {
                    subscription.subscription_id:
                        {
                            'subscription': subscription,
                            'resource_groups':
                                {
                                    group['id']: group
                                    for group in resource_groups
                                }
                        }
                }
            )

            # Record the results for this subscription by resource group identifier.
            by_resource_group_results.update(
                {
                    group['id']:
                        {
                            'group': group,
                            'subscription': subscription,
                        }
                    for group in resource_groups
                }
            )

            # Record resource groups by region (location) code.
            for group in resource_groups:
                gl = group['location']
                if gl not in by_resource_group_location_results.keys():
                    by_resource_group_location_results[gl] = {}

                by_resource_group_location_results[gl][group['id']] = {
                    group['id']: group | {'subscription': subscription}
                }

        # Update the class variables with the collected results.
        CachedSubscriptions.subscriptions = by_subscription_results
        CachedSubscriptions.resource_groups = by_resource_group_results
        CachedSubscriptions.by_group_location_results = by_resource_group_location_results

        from datetime import datetime
        CachedSubscriptions.last_collected = datetime.now()

        if CachedSubscriptions.refresh_thread is None:
            from threading import Thread
            CachedSubscriptions.refresh_thread = Thread(target=CachedSubscriptions.refresh_all_subscriptions, daemon=True)

    @staticmethod
    def get_subscription(subscription_id: str) -> Subscription | None:
        """
        Safely returns a Subscription object if it exists.
        :param subscription_id: The subscription ID to look up.
        :return: Subscription object or None.
        """
        if CachedSubscriptions.subscriptions.get(subscription_id):
            return CachedSubscriptions.subscriptions[subscription_id]['subscription']

        else:
            return None

    @staticmethod
    def _refresh_thread():
        from time import sleep

        while True:
            CachedSubscriptions.refresh_all_subscriptions()
            sleep(600)  # Sleep for 10 minutes before refreshing again


class MsalFileCredential:
    def __init__(self, credential_file: str, client_id: str = None):
        from os.path import abspath, expanduser, exists

        self.credential_file = abspath(expanduser(credential_file))
        self.client_id = client_id or '04b07795-8ddb-461a-bbee-02f9e1bf7b46'    # Default client ID for Azure CLI
        self.cache = SerializableTokenCache()

        if exists(self.credential_file):
            with open(self.credential_file, 'r') as f:
                self.cache.deserialize(f.read())

        self.app = PublicClientApplication(
            client_id=self.client_id,
            token_cache=self.cache
        )

    def get_token(self, *scopes, **kwargs):
        accounts = self.app.get_accounts()
        if not accounts:
            # See what is inside the cache for the client_id
            import msal
            all_accounts = self.cache.search(msal.TokenCache.CredentialType.ACCOUNT)
            raise Exception(f'No accounts found in {self.credential_file} for client_id {self.client_id}. Cache contents: {[acc.get("username") for acc in all_accounts]}.')

        result = self.app.acquire_token_silent(list(scopes), account=accounts[0])

        if result and 'access_token' in result:
            # Azure SDK expects an AccessToken object with a token and expires_in
            from time import time
            return AccessToken(result['access_token'], int(result.get('expires_in', 3600) + time()))

        raise Exception(f'Failed to acquire token from {self.credential_file} cache.')


def get_credential():
    """
        Retrieves Azure credentials based on the configuration in the environment. It supports both file-based and
        environment-based credentials.
    Returns: An Azure credential object that can be used to authenticate with Azure services.
    """

    from CloudHarvestCoreTasks.environment import Environment
    if Environment.get('platforms.azure.credentials_source') == 'file' and Environment.get('platforms.azure.credentials_file'):
        logger.debug(f'Source Azure credentials from {Environment.get("platforms.azure.credentials_file")}.')

        # Read the credentials file and return the profile
        credential = MsalFileCredential(
            credential_file=Environment.get('platforms.azure.credentials_file'),
            client_id=Environment.get('platforms.azure.client_id')
        )

    else:
        logger.debug('Source Azure credentials from environment.')
        # Use the default credential chain
        credential = DefaultAzureCredential()

    return credential
