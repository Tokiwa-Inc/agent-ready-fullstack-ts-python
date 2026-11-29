#!/usr/bin/perl
use strict;
use warnings;
use POSIX qw(WNOHANG);

my $SAMPLE_SECONDS = 0.5;

my ($record, @command) = @ARGV;
@command or die "usage: watch-memory.pl RECORD COMMAND [ARGUMENT...]\n";
resident_kib_of_the_tree($$);

my $pid = fork() // die "watch-memory: cannot fork: $!\n";
if ($pid == 0) {
    exec { $command[0] } @command;
    die "watch-memory: cannot run $command[0]: $!\n";
}

for my $signal (qw(HUP INT TERM)) {
    $SIG{$signal} = sub { kill $signal, $pid };
}

my $peak = 0;
while (waitpid($pid, WNOHANG) == 0) {
    my $resident = eval { resident_kib_of_the_tree($pid) } // stop_and_die($@);
    $peak = $resident if $resident > $peak;
    select(undef, undef, undef, $SAMPLE_SECONDS);
}
my $status = $?;

open(my $out, ">", $record) or die "watch-memory: cannot write $record: $!\n";
print {$out} int($peak / 1024), "\n";
close($out) or die "watch-memory: cannot write $record: $!\n";

exit($status & 127 ? 128 + ($status & 127) : $status >> 8);

sub stop_and_die {
    my ($why) = @_;
    kill "TERM", $pid;
    die $why;
}

sub resident_kib_of_the_tree {
    my ($root) = @_;
    open(my $ps, "-|", "ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "rss=")
        or die "watch-memory: cannot run ps: $!\n";
    my (%children, %resident);
    while (my $line = <$ps>) {
        my ($process, $parent, $kib) = split " ", $line;
        push @{ $children{$parent} }, $process;
        $resident{$process} = $kib;
    }
    close($ps) or die "watch-memory: ps failed with status $?\n";
    exists $resident{$root} or die "watch-memory: ps does not list process $root\n";
    my $sum = 0;
    my @queue = ($root);
    while (defined(my $process = shift @queue)) {
        $sum += $resident{$process};
        push @queue, @{ $children{$process} // [] };
    }
    return $sum;
}
