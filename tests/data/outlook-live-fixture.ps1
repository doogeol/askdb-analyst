# Fixtures for the real PowerShell script. No Outlook or user profile is opened.
function Get-Process { param($Name) return $true }

function FixtureCollection($values) {
  $collection = [pscustomobject]@{ Rows = @($values); Count = @($values).Count; At = 0 }
  Add-Member -InputObject $collection -Name Item -MemberType ScriptMethod -Value { param($i) $this.Rows[$i - 1] }
  Add-Member -InputObject $collection -Name Sort -MemberType ScriptMethod -Value { param($property, $descending) }
  Add-Member -InputObject $collection -Name Restrict -MemberType ScriptMethod -Value { param($filter) $this }
  Add-Member -InputObject $collection -Name SetColumns -MemberType ScriptMethod -Value { param($columns) }
  Add-Member -InputObject $collection -Name GetFirst -MemberType ScriptMethod -Value { $this.At = 0; $this.Rows[0] }
  Add-Member -InputObject $collection -Name GetNext -MemberType ScriptMethod -Value { $this.At += 1; $this.Rows[$this.At] }
  return $collection
}

function FixtureMail($id, $received, $subject, $body) {
  return [pscustomobject]@{
    EntryID=$id; MessageClass='IPM.Note'; Subject=$subject; Body=$body
    SenderName='Fixture author'; SenderEmailAddress='fixture@example.test'; To='Validation'; CC=''
    ReceivedTime=[datetime]$received; SentOn=[datetime]$received; CreationTime=[datetime]$received
    LastModificationTime=[datetime]'2026-12-15'; Size=128; Attachments=(FixtureCollection @())
  }
}

function FixtureStore($kind, $id, $file) {
  $store = [pscustomobject]@{ DisplayName='Archive'; ExchangeStoreType=$kind; StoreID=$id; FilePath=$file }
  $wanted = FixtureMail 'CC01' '2026-11-12' 'Scoped mail' 'chosenfixtureterm'
  $old = FixtureMail 'CC02' '2024-05-01' 'Old mail' 'oldfixtureterm'
  $other = FixtureMail 'CC03' '2026-11-12' 'Other folder' 'excludedfixtureterm'
  $inbox = [pscustomobject]@{ EntryID='BB01'; Name='Project'; Store=$store; DefaultItemType=0
    UnReadItemCount=0; Items=(FixtureCollection @($wanted,$old)); Folders=(FixtureCollection @()) }
  if ($env:ASKDB_FIXTURE_OLD_MAIL -eq '508' -and $id -eq 'AAAA') {
    $messages = foreach ($index in 1..508) {
      $message = FixtureMail ('AB{0:X4}' -f $index) '2022-01-01' "보관 메일 $index" "archivedfixtureterm $index"
      $message.LastModificationTime = $message.LastModificationTime.AddSeconds($index)
      $message
    }
    $inbox.Items = FixtureCollection $messages
  }
  $unused = [pscustomobject]@{ EntryID='BB02'; Name='Unused'; Store=$store; DefaultItemType=0
    UnReadItemCount=0; Items=(FixtureCollection @($other)); Folders=(FixtureCollection @()) }
  $root = [pscustomobject]@{ EntryID='AA01'; Name='Archive root'; Store=$store; DefaultItemType=0
    UnReadItemCount=0; Items=(FixtureCollection @()); Folders=(FixtureCollection @($inbox,$unused)) }
  Add-Member -InputObject $store -Name Root -MemberType NoteProperty -Value $root
  Add-Member -InputObject $store -Name GetRootFolder -MemberType ScriptMethod -Value { $this.Root }
  Add-Member -InputObject $store -Name GetDefaultFolder -MemberType ScriptMethod -Value {
    param($id)
    if ($id -eq 6) { return $this.Root.Folders.Rows[0] }
    throw 'No default folder'
  }
  return $store
}

function New-Object {
  param([Parameter(Position=0)] $TypeName, [Parameter(Position=1)] $ArgumentList, $ComObject)
  if ($ComObject -ne 'Outlook.Application') {
    return Microsoft.PowerShell.Utility\New-Object -TypeName $TypeName -ArgumentList $ArgumentList
  }
  $mailbox = FixtureStore 3 'AAAA' $env:ASKDB_FIXTURE_COM_PATH
  $public = FixtureStore 2 'BBBB' $env:ASKDB_FIXTURE_COM_PATH
  $different = FixtureStore 3 'CCCC' ($env:ASKDB_FIXTURE_COM_PATH + '.other')
  $namespace = [pscustomobject]@{ Stores=(FixtureCollection @($different,$public,$mailbox)); Mailbox=$mailbox }
  Add-Member -InputObject $namespace -Name GetFolderFromID -MemberType ScriptMethod -Value {
    param($id, $store)
    if ($store -ne 'AAAA' -or $id -ne 'BB01') { throw 'Wrong mailbox or folder' }
    return $this.Mailbox.Root.Folders.Rows[0]
  }
  $outlook = [pscustomobject]@{ FixtureNamespace=$namespace }
  Add-Member -InputObject $outlook -Name GetNamespace -MemberType ScriptMethod -Value { param($name) $this.FixtureNamespace }
  return $outlook
}
